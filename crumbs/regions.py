"""Read saved SAM 3.1 best masks offline, with no new model calls.

The old runner saved counts and the best mask per prompt. Only the matching
full SHA-256 filenames correspond to originals. Other frames, stale files and
empty masks are common in the output directory.
"""
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from PIL import Image

from . import config, runs


MODEL = "sam-3.1"
ALGO = "regions-v1(best-mask,coverage-4dp)"
PROMPTS = {"sign", "menu", "receipt", "dish", "storefront"}


def _mask(path, expected, aspect):
    """Read bounded, binary PNGs and verify against the manifest's rounded coverage."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024**2:
            return "unreadable", None
        data = path.read_bytes()
        with Image.open(BytesIO(data), formats=["PNG"]) as mask:
            if mask.mode not in ("L", "1") or max(mask.size) > 4096:
                return "invalid", None
            w, h = mask.size
            if abs(w * aspect[1] - h * aspect[0]) > max(aspect):
                return "aspect", None
            hist = mask.convert("L").histogram()
            if sum(hist[1:-1]):
                return "invalid", None
            coverage = hist[255] / (w * h)
            if abs(coverage - expected) > 0.00005 + 1e-12:
                return "coverage", None
            box = mask.getbbox()
            if not box:
                return "empty", None
            return "usable", (coverage, w, h, *box, sha256(data).hexdigest())
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return "unreadable", None


def _preview_size(digest):
    path = config.ANALYSIS_DIR / f"{digest}.jpg"
    try:
        with Image.open(path, formats=["JPEG"]) as image:
            return image.size
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None


def _probability(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _read(root, hashes, counts):
    seen = set()
    masks = root / "masks"
    if masks.is_symlink() or not masks.is_dir():
        raise ValueError("Expected a local masks directory")
    with (root / "results.jsonl").open("rb") as stream:
        for index, line in enumerate(stream, 1):
            message = f"Invalid SAM result at line {index}"
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                raise ValueError(message) from None
            if not isinstance(record, dict) or not isinstance(record.get("file"), str):
                raise ValueError(message)
            filename = record["file"]
            if re.fullmatch(r"[a-f0-9]{64}-[0-9]+\.jpg", filename):
                counts["auxiliary"] += 1
                continue
            if not re.fullmatch(r"[a-f0-9]{64}\.jpg", filename) or filename in seen:
                raise ValueError(message)
            seen.add(filename)
            key = filename[:-4]
            prompts = record.get("prompts")
            if not isinstance(prompts, dict) or not prompts or not prompts.keys() <= PROMPTS:
                raise ValueError(message)
            if key not in hashes:
                counts["unknown_photo"] += 1
                continue
            preview = _preview_size(key)
            validated, boxes = {}, []
            for prompt, item in sorted(prompts.items()):
                if not isinstance(item, dict) or type(item.get("n")) is not int or item["n"] < 0:
                    raise ValueError(message)
                n = item["n"]
                if not n:
                    validated[prompt] = {"n": 0}
                    continue
                score, expected = item.get("top"), item.get("coverage")
                if not _probability(score) or not _probability(expected):
                    raise ValueError(message)
                path = masks / f"{key}__{prompt}.png"
                state, box = _mask(path, expected, preview) if preview else ("missing_preview", None)
                validated[prompt] = {"n": n, "top": score, "coverage": expected, "state": state}
                counts[state] += 1
                if box:
                    boxes.append((prompt, score, *box))
            yield key, json.dumps(validated, sort_keys=True), boxes


def import_sam(conn, root: Path):
    """Validate before taking the write lock. Replays can pick up repaired masks."""
    hashes = dict(conn.execute("SELECT content_hash,id FROM media_items"))
    counts = Counter()
    scans = list(_read(root, hashes, counts))
    if not scans:
        raise ValueError("No results match imported photos")
    digest = sha256()
    for scan in sorted(scans):
        digest.update(json.dumps(scan).encode())
    ref = digest.hexdigest()
    stats = {"photos": len(scans), "new": 0, **dict(counts)}
    with runs.run(conn, "import-sam", ALGO) as run, conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM source_imports WHERE kind='sam' AND source_ref=?", (ref,)).fetchone():
            imported = conn.execute("""INSERT INTO source_imports(kind,scope,source_ref,provenance)
                                       VALUES ('sam','saved SAM 3.1 scans',?,'inferred')""", (ref,)).lastrowid
            for key, summary, boxes in scans:
                scan_id = conn.execute(
                    """INSERT INTO region_scans(media_id,import_id,run_id,model,prompts_json)
                       VALUES (?,?,?,?,?)""", (hashes[key], imported, run.id, MODEL, summary)).lastrowid
                conn.executemany(
                    """INSERT INTO regions(scan_id,prompt,score,coverage,width,height,x0,y0,x1,y1,mask_hash)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""", [(scan_id, *box) for box in boxes])
                stats["new"] += len(boxes)
        run.stats = stats
    return stats
