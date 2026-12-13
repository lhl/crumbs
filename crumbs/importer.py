"""Photo importer (IMP-01): scan a tree, hash-dedupe, record EXIF facts,
and render downscaled analysis JPEGs that local models can read.

Originals are never modified or copied. Analysis images (long edge 1024 px)
are the only derived media, written under CRUMBS_DATA_DIR/analysis/<hash>.jpg.
WebP uses Pillow to handle orientation on animated frames. Other photos
use ImageMagick. ExifTool supplies metadata in batches.
"""

import math
import subprocess
import sys
import tempfile
from pathlib import Path

from .images import MAGICK, jpeg_status, scaled_jpeg, webp_frame
from . import config, originals
from .capture import capture_fields
from .exif import TIME_TAGS, read_exif
from .originals import IMAGE_EXTS, content_hash


def _complete_jpeg(path: Path) -> bool:
    """Private legacy copies can retain metadata, but must still decode."""
    return jpeg_status(path, 1024) in ("ok", "metadata")


def make_analysis_image(src: Path, dest: Path) -> bool:
    if dest.is_symlink():
        return False
    if _complete_jpeg(dest):
        return True
    try:
        if dest.exists() and src.samefile(dest):
            return False
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            output = Path(tmp) / "frame.jpg"
            # Select frame zero for multi-image HEICs. Publish only a
            # complete JPEG after conversion succeeds, even on concurrent scans.
            if src.suffix.lower() == ".webp":
                with src.open("rb") as stream:
                    output.write_bytes(scaled_jpeg(webp_frame(stream), 85))
            else:
                subprocess.run(
                    [MAGICK, f"{src.absolute()}[0]", "-auto-orient", "-resize", "1024x1024>",
                     "-strip", "-quality", "85", str(output)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True,
                )
            if jpeg_status(output, 1024) != "ok":
                return False
            output.chmod(0o600)
            output.replace(dest)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return True


def _photo_row(f, root, row, digest, import_id):
    rel = str(f.relative_to(root))
    t = capture_fields(rel, row)
    gps = (row.get("GPSLatitude"), row.get("GPSLongitude"))
    null_island = gps == (0, 0)
    if null_island or any(type(x) not in (int, float) or not math.isfinite(x) or abs(x) > limit
                          for x, limit in zip(gps, (90, 180))):
        gps = (None, None)
    return (digest, str(f), rel, t["captured_at"], t["captured_at_source"],
            t["captured_local"], t["captured_offset_min"], t["captured_precision"], t["gps_utc"],
            *gps, row.get("Model"), row.get("ImageWidth"), row.get("ImageHeight"), import_id, int(null_island))


def _save_keys(conn, tagged):
    if not tagged:
        return 0
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    return conn.executemany("""INSERT INTO photo_asset_keys(media_id,asset_key)
        SELECT id,? FROM media_items WHERE content_hash=?
        ON CONFLICT(media_id) DO NOTHING""", (
        (key, digest) for digest, tag in tagged if (key := originals.asset_key(secret, tag))
    )).rowcount


def import_photos(conn, root: Path, scope: str) -> dict:
    root = root.expanduser().absolute()
    if not root.is_dir():
        raise ValueError("Expected a directory of photos")
    files = sorted(f for f in root.rglob("*") if f.is_file() and f.suffix.lower() in IMAGE_EXTS)
    exif = read_exif(files)
    with conn:
        import_id = conn.execute(
            "INSERT INTO source_imports (kind, scope, source_ref) VALUES ('photos', ?, ?)", (scope, str(root))
        ).lastrowid
    stats = {"scanned": len(files), "inserted": 0, "duplicate": 0, "analysis_failed": 0, "linked": 0}
    # Neither hashing nor ImageMagick needs a database lock. Commit bounded
    # chunks so an interrupted scan can reuse already completed observations.
    for i in range(0, len(files), 64):
        rows = []
        for f in files[i:i+64]:
            digest = content_hash(f)
            rows.append(_photo_row(f, root, exif.get(str(f), {}), digest, import_id))
            if not make_analysis_image(f, config.ANALYSIS_DIR / f"{digest}.jpg"):
                stats["analysis_failed"] += 1
        with conn:
            inserted = conn.executemany(
                """INSERT INTO media_items
                   (id, content_hash, source_path, rel_path, captured_at, captured_at_source,
                    captured_local, captured_offset_min, captured_precision, gps_utc,
                    gps_lat, gps_lon, camera_model, width, height, import_id, gps_null_island)
                   VALUES ((SELECT last_id+1 FROM media_sequence), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(content_hash) DO NOTHING""", rows
            ).rowcount
            if inserted < len(rows):
                stats["linked"] += originals.remember(conn, ((r[0], r[1]) for r in rows), import_id)
            _save_keys(conn, [(r[0], tag) for r in rows if (tag := exif.get(r[1], {}).get("ContentIdentifier"))])
        stats["inserted"] += inserted
        stats["duplicate"] += len(rows) - inserted
    return stats


def index_live_photos(conn):
    """Fill missing maker-note keys from verified originals, including relinked files."""
    stats = {"checked": 0, "unavailable": 0, "verified": 0, "added": 0}
    extras = originals.locations(conn)
    files = {}
    for mid, source, digest in conn.execute("""
            SELECT m.id,m.source_path,m.content_hash FROM media_items m
            LEFT JOIN photo_asset_keys p ON m.id=p.media_id WHERE p.media_id IS NULL"""):
        stats["checked"] += 1
        path, _ = originals.verified(source, digest, extras.get(mid, ()))
        if path:
            files[path] = digest
        else:
            stats["unavailable"] += 1
    metadata = read_exif(list(files), ["-Apple:ContentIdentifier"])
    tagged = []
    for path, digest in files.items():
        if not originals.verified(str(path), digest)[0]:
            stats["unavailable"] += 1
            continue
        stats["verified"] += 1
        if tag := metadata.get(str(path), {}).get("ContentIdentifier"):
            tagged.append((digest, tag))
    with conn:
        stats["added"] = _save_keys(conn, tagged)
    stats["paired"] = conn.execute("SELECT count(*) FROM live_photo_pairs").fetchone()[0]
    return stats


def backfill_time(conn, batch: int = 2000, reader=read_exif) -> dict:
    """Re-read capture-time tags from the originals for photos imported
    before migration m3 (AUDIT BUG-07/10): fills the recorded UTC offset and
    GPS time, and dates untimed photos from file names or folders. Only
    empty fields are filled; recorded values are never replaced. Originals
    that are no longer reachable are counted and skipped."""
    rows = conn.execute(
        "SELECT id, content_hash, source_path, rel_path, captured_local, captured_offset_min, gps_utc, "
        "captured_at_source, captured_precision "
        "FROM media_items WHERE captured_offset_min IS NULL OR gps_utc IS NULL OR captured_local IS NULL "
        "ORDER BY id").fetchall()
    stats = {"checked": 0, "missing_original": 0, "unverified_original": 0,
             "offset_filled": 0, "gps_utc_filled": 0, "dated": {}}
    extras = originals.locations(conn)
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        verified = {r["id"]: originals.verified(r["source_path"], r["content_hash"], extras.get(r["id"], ()))
                    for r in chunk}
        present = [path for path, _ in verified.values() if path is not None]
        exif = reader(present, TIME_TAGS) if present else {}
        updates = []
        for r in chunk:
            stats["checked"] += 1
            path, status = verified[r["id"]]
            # A moved file can be replaced between the initial digest and
            # the end of the metadata read. Check the exact path again.
            if path is not None and originals.verified(str(path), r["content_hash"])[0] is None:
                path, status = None, "changed"
            if path is None:
                stats["missing_original" if status == "missing" else "unverified_original"] += 1
            # File and folder dates refer to the first import even if it has moved.
            t = capture_fields(r["rel_path"], exif.get(str(path), {}) if path is not None else {})
            recovered = r["captured_local"] is None and t["captured_local"] is not None
            fields = {}
            if recovered:
                fields.update({key: t[key] for key in ("captured_local", "captured_precision", "captured_at_source")})
                stats["dated"][t["captured_at_source"]] = stats["dated"].get(t["captured_at_source"], 0) + 1
            if (r["captured_offset_min"] is None and t["captured_offset_min"] is not None
                    and (recovered or (r["captured_at_source"] == "exif" and t["captured_local"] == r["captured_local"]))):
                fields["captured_offset_min"] = t["captured_offset_min"]
                stats["offset_filled"] += 1
            if r["gps_utc"] is None and t["gps_utc"] is not None:
                fields["gps_utc"] = t["gps_utc"]
                stats["gps_utc_filled"] += 1
            if fields:
                updates.append((r, fields))
        # Hold the writer lock only while saving. Never overwrite clock
        # evidence supplied by another process during the file checks.
        with conn:
            for before, fields in updates:
                assignments = ",".join(f"{key}=?" for key in fields)
                saved = conn.execute(f"""
                    UPDATE media_items SET {assignments}
                    WHERE id=? AND content_hash=? AND captured_local IS ? AND captured_offset_min IS ?
                      AND gps_utc IS ? AND captured_at_source IS ? AND captured_precision IS ?
                """, (*fields.values(), before["id"], before["content_hash"], before["captured_local"],
                      before["captured_offset_min"], before["gps_utc"], before["captured_at_source"],
                      before["captured_precision"]))
                if not saved.rowcount:
                    raise ValueError("Photo or clock evidence changed during backfill. Check the archive and retry.")
        print(f"backfill-time: {min(i + batch, len(rows))}/{len(rows)}", file=sys.stderr, flush=True)
    return stats
