"""Paired venue-name reads. Labels stay in the scorer, away from the model."""

from pathlib import Path
import subprocess
import tempfile
import time

from . import config, crops, extract, importer, model_check, model_endpoints, score
from .images import MAGICK


ARMS = ("whole", "center", "region")


def _archive(conn, labels):
    """Choose a single text box by score, without consulting the label or extraction."""
    for mid, item in sorted(labels.items()):
        if "visible_name" not in item:
            continue
        row = conn.execute(
            """SELECT r.id,m.content_hash FROM current_regions r JOIN media_items m ON m.id=r.media_id
               WHERE r.media_id=? AND r.prompt IN ('sign','menu','receipt','storefront')
               ORDER BY r.score DESC,r.prompt,r.id LIMIT 1""", (mid,)).fetchone()
        if not row:
            continue
        rid, digest = row
        center = crops.crop(conn, mid, rid, center=True)
        region = crops.crop(conn, mid, rid)
        whole = config.ANALYSIS_DIR / f"{digest}.jpg"
        if not center or not region or center[1] != region[1] or not whole.is_file() or whole.is_symlink():
            yield None
            continue
        yield item["visible_name"][-1], whole, center[0], region[0], region[1]


def _generated(root):
    """Generated scene positions are supplied rectangles, never scored as SAM output."""
    for case, (x, y) in {"menu": (96, 120), "sign": (1960, 1170),
                          "receipt": (1020, 730), "blank": (720, 640)}.items():
        text, _ = model_check.CASES[case]
        card, scene, preview = root / "card.jpg", root / "scene.jpg", root / f"{case}.jpg"
        model_check._draw(card, text)
        subprocess.run([MAGICK, "-size", "3000x2000", "xc:#eef2ed", str(card),
                        "-geometry", f"+{x}+{y}", "-composite", "-strip", str(scene)],
                       check=True, capture_output=True, timeout=20)
        if not importer.make_analysis_image(scene, preview):
            raise ValueError("Cannot build synthetic scene")
        data = scene.read_bytes()
        box = {"x0": x, "y0": y, "x1": x + 960, "y1": y + 540, "width": 3000, "height": 2000}
        yield (text.partition("\n")[0], preview, crops._render(data, "jpeg", box, center=True),
               crops._render(data, "jpeg", box), "generated")


def _run(examples, root, source):
    target = model_endpoints.endpoint("vision")
    truth, origins = {}, {}
    predictions = {key: {} for key in ARMS}
    elapsed = {key: 0.0 for key in ARMS}
    failed = unavailable = calls = matched = 0
    for item in examples:
        matched += 1
        if not item:
            unavailable += 1
            continue
        name, whole, center, region, origin = item
        if not center or not region:
            unavailable += 1
            continue
        if calls == 0:
            target.key()
        paths = {"whole": whole, "center": root / "center.jpg", "region": root / "region.jpg"}
        paths["center"].write_bytes(center)
        paths["region"].write_bytes(region)
        values = {}
        for arm, path in paths.items():
            started = time.monotonic()
            calls += 1
            try:
                values[arm] = extract.extract_one(path, target=target)["parsed"]
            except Exception as exc:
                # An outage must stop the experiment, not trigger a request for every photo.
                if model_endpoints.failure(exc)[1]:
                    raise
                failed += 1
                break
            finally:
                elapsed[arm] += time.monotonic() - started
        if len(values) != len(ARMS):
            continue
        truth[matched], origins[matched] = name, origin
        for arm, data in values.items():
            predictions[arm][matched] = data

    def report(subset):
        return {key: score.name_readings(subset, values) for key, values in predictions.items()}

    return {"inputs": source, "model": target.storage_model, "checkpoint": target.checkpoint,
            "matched": matched, "unavailable": unavailable, "failed": failed, "complete": len(truth),
            "reads": calls, "seconds": {k: round(elapsed[k], 2) for k in ARMS}, "scores": report(truth),
            "by_crop_source": {value: report({k: v for k, v in truth.items() if origins[k] == value})
                               for value in sorted(set(origins.values()))}}


def compare(conn):
    with tempfile.TemporaryDirectory() as tmp:
        return _run(_archive(conn, score.latest_labels(conn)), Path(tmp), "owner judgments and saved SAM boxes")


def synthetic():
    with tempfile.TemporaryDirectory() as tmp:
        return _run(_generated(Path(tmp)), Path(tmp), "generated photos and supplied rectangles")
