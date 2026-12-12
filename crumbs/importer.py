"""Photo importer (IMP-01): scan a tree, hash-dedupe, record EXIF facts,
and render downscaled analysis JPEGs that local models can read.

Originals are never modified or copied. Analysis images (long edge 1024 px)
are the only derived media, written under CRUMBS_DATA_DIR/analysis/<hash>.jpg.
HEIC and every other source format go through ImageMagick, which the dev and
processing boxes both have; EXIF comes from exiftool in batch.
"""

import hashlib
import subprocess
import sys
from pathlib import Path

from .images import MAGICK
from . import config
from .capture import capture_fields
from .exif import TIME_TAGS, read_exif

IMAGE_EXTS = {".heic", ".jpg", ".jpeg", ".png"}


def content_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_analysis_image(src: Path, dest: Path) -> bool:
    if dest.exists():
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    # "[0]" selects the first frame: multi-frame HEICs otherwise make
    # ImageMagick write dest-0.jpg, dest-1.jpg, ... with returncode 0 and
    # no dest at all (found on burst exports in the 2025/2026 import).
    r = subprocess.run(
        [MAGICK, f"{src}[0]", "-auto-orient", "-resize", "1024x1024>", "-strip", "-quality", "85", str(dest)],
        capture_output=True, text=True,
    )
    if r.returncode != 0 or not dest.exists():
        print(f"warn: analysis image failed for {src}: {r.stderr.strip()[:160]}", file=sys.stderr)
        return False
    return True


def import_photos(conn, root: Path, scope: str) -> dict:
    files = sorted(
        f for f in root.rglob("*") if f.is_file() and f.suffix.lower() in IMAGE_EXTS
    )
    exif = read_exif(files)
    cur = conn.execute(
        "INSERT INTO source_imports (kind, scope, source_ref) VALUES ('photos', ?, ?)",
        (scope, str(root)),
    )
    import_id = cur.lastrowid
    stats = {"scanned": len(files), "inserted": 0, "duplicate": 0, "analysis_failed": 0}
    for f in files:
        digest = content_hash(f)
        row = exif.get(str(f), {})
        rel = str(f.relative_to(root))
        t = capture_fields(rel, row)
        gps = (row.get("GPSLatitude"), row.get("GPSLongitude"))
        null_island = gps == (0, 0)  # cameras without a fix write 0,0 (migrations m8)
        if null_island:
            gps = (None, None)
        try:
            conn.execute(
                """INSERT INTO media_items
                   (content_hash, source_path, rel_path, captured_at, captured_at_source,
                    captured_local, captured_offset_min, captured_precision, gps_utc,
                    gps_lat, gps_lon, camera_model, width, height, import_id, gps_null_island)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    digest, str(f), rel, t["captured_at"], t["captured_at_source"],
                    t["captured_local"], t["captured_offset_min"], t["captured_precision"], t["gps_utc"],
                    *gps,
                    row.get("Model"), row.get("ImageWidth"), row.get("ImageHeight"),
                    import_id, int(null_island),
                ),
            )
            stats["inserted"] += 1
        except Exception as e:
            if "UNIQUE" in str(e):
                stats["duplicate"] += 1
            else:
                raise
        if not make_analysis_image(f, config.ANALYSIS_DIR / f"{digest}.jpg"):
            stats["analysis_failed"] += 1
    conn.commit()
    return stats


def backfill_time(conn, batch: int = 2000, reader=read_exif) -> dict:
    """Re-read capture-time tags from the originals for photos imported
    before migration m3 (AUDIT BUG-07/10): fills the recorded UTC offset and
    GPS time, and dates untimed photos from file names or folders. Only
    empty fields are filled; recorded values are never replaced. Originals
    that are no longer reachable are counted and skipped."""
    rows = conn.execute(
        "SELECT id, source_path, rel_path, captured_local, captured_offset_min, gps_utc, captured_at_source "
        "FROM media_items WHERE captured_offset_min IS NULL OR gps_utc IS NULL OR captured_local IS NULL "
        "ORDER BY id").fetchall()
    stats = {"checked": 0, "missing_original": 0, "offset_filled": 0, "gps_utc_filled": 0, "dated": {}}
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        present = [Path(r["source_path"]) for r in chunk if Path(r["source_path"]).exists()]
        exif = reader(present, TIME_TAGS) if present else {}
        for r in chunk:
            stats["checked"] += 1
            if not Path(r["source_path"]).exists():
                stats["missing_original"] += 1
            t = capture_fields(r["rel_path"], exif.get(r["source_path"], {}))
            if r["captured_local"] is None and t["captured_local"] is not None:
                conn.execute(
                    "UPDATE media_items SET captured_local=?, captured_precision=?, captured_at_source=? WHERE id=?",
                    (t["captured_local"], t["captured_precision"], t["captured_at_source"], r["id"]))
                stats["dated"][t["captured_at_source"]] = stats["dated"].get(t["captured_at_source"], 0) + 1
            elif (r["captured_offset_min"] is None and t["captured_offset_min"] is not None
                  and r["captured_at_source"] == "exif" and t["captured_local"] == r["captured_local"]):
                conn.execute("UPDATE media_items SET captured_offset_min=? WHERE id=?", (t["captured_offset_min"], r["id"]))
                stats["offset_filled"] += 1
            if r["gps_utc"] is None and t["gps_utc"] is not None:
                conn.execute("UPDATE media_items SET gps_utc=? WHERE id=?", (t["gps_utc"], r["id"]))
                stats["gps_utc_filled"] += 1
        conn.commit()
        print(f"backfill-time: {min(i + batch, len(rows))}/{len(rows)}", flush=True)
    return stats
