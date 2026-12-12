"""Explicit, local-only MOV and MP4 reader. Frames never enter the photo pipeline."""

from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image

from . import capture, images, originals

SUFFIXES = {".mov", ".mp4", ".m4v"}
VERSION = "video-v1(keyframes=4,long-edge=1024)"
# Do not let probing or decoding follow playlist URLs or external tracks.
_INPUT = ["-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]


def _json(args):
    raw = subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    return json.loads(raw.stdout)


def _probe(path):
    data = _json(["ffprobe", "-v", "error", *_INPUT, "-select_streams", "V:0", "-show_entries",
                  "stream=width,height,duration:format=duration", "-of", "json", str(path)])
    stream, = data["streams"]
    w, h = stream["width"], stream["height"]
    if min(w, h) < 1 or max(w, h) > 16_384 or w*h > 65_000_000:
        raise ValueError("Unsupported video dimensions")
    duration = stream.get("duration", data["format"].get("duration"))
    seconds = float(duration) if duration and duration != "N/A" else None
    if seconds is not None and (not math.isfinite(seconds) or not 0 < seconds < 2**31):
        raise ValueError("Unsupported video duration")
    return w, h, round(seconds * 1000) if seconds is not None else None


def _frames(path, duration_ms):
    interval = max(0.001, (duration_ms or 4000) / 4000)
    filters = (f"select='eq(key,1)*if(isnan(prev_selected_t),1,gte(t-prev_selected_t,{interval:.6f}))',"
               "scale='min(1024,iw)':'min(1024,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2")
    frames = []
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *_INPUT, "-threads", "2",
                        "-skip_frame", "nokey", "-i", str(path), "-map", "0:V:0", "-an", "-sn", "-dn",
                        "-map_metadata", "-1", "-vf", filters, "-frames:v", "4", "-c:v", "png", "-threads", "1",
                        "-fps_mode", "passthrough", "-enc_time_base", "1:1000", "-frame_pts", "1",
                        "-f", "image2", str(folder / "%d.png")],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True)
        for file in folder.glob("*.png"):
            at = int(file.stem)
            if not 0 <= at < 2**63:
                continue
            with Image.open(file, formats=["PNG"]) as frame:
                if max(frame.size) > 1024:
                    raise ValueError("Unexpected keyframe size")
                clean = Image.new("RGB", frame.size, "white")
                clean.paste(frame, mask=frame.getchannel("A") if "A" in frame.getbands() else None)
                payload = images.scaled_jpeg(clean, 85)
            frames.append((at, payload, hashlib.sha256(payload).hexdigest()))
    if not 1 <= len(frames) <= 4:
        raise ValueError("Could not sample video keyframes")
    return sorted(frames)


def _timestamp(value):
    if not isinstance(value, str) or not re.match(r"^[0-9]{4}:[0-9]{2}:[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value):
        return None
    try:
        return datetime.fromisoformat(value[:10].replace(":", "-") + value[10:])
    except ValueError:
        return None


def _clock(rel, tags):
    # Movie headers need not represent camera wall time. Preserve them apart
    # from the dedicated capture tag and never infer a UTC offset from them.
    moment = _timestamp(tags.get("CreationDate")) or _timestamp(tags.get("DateTimeOriginal"))
    if moment:
        local = moment.replace(tzinfo=None).isoformat(" ", timespec="seconds")
        delta = moment.utcoffset()
        if delta is not None and abs(delta.total_seconds()) <= 14 * 3600 and not delta.total_seconds() % 60:
            utc = moment.astimezone(timezone.utc).replace(tzinfo=None).isoformat(" ", timespec="seconds")
            return local, utc, int(delta.total_seconds() / 60), "second", "video-date"
        return local, None, None, "second", "video-date"
    fields = capture.capture_fields(rel, {})
    local = fields["captured_local"]
    if fields["captured_precision"] == "day":
        local = local[:10]
    return local, None, None, fields["captured_precision"], fields["captured_at_source"]


def _metadata(path, rel, secret):
    tags, = _json(["exiftool", "-json", "-n", "-CreationDate", "-DateTimeOriginal", "-CreateDate",
                   "-GPSLatitude", "-GPSLongitude", "-Keys:ContentIdentifier", str(path)])
    header = _timestamp(tags.get("CreateDate"))
    gps = tags.get("GPSLatitude"), tags.get("GPSLongitude")
    if gps == (0, 0) or any(type(v) not in (float, int) or not -limit <= v <= limit
                            for v, limit in zip(gps, (90, 180))):
        gps = None, None
    key = originals.asset_key(secret, tags.get("ContentIdentifier"))
    return (*_clock(rel, tags), header.isoformat(" ") if header else None, *gps, key)


def _files(source):
    if source.is_symlink():
        raise ValueError("Select a video or directory directly")
    if source.is_file() and source.suffix.lower() in SUFFIXES:
        return source.parent, [source]
    if not source.is_dir():
        raise ValueError("Select a local MOV, MP4 or M4V file or a video directory")
    return source, sorted(f for f in source.rglob("*") if f.suffix.lower() in SUFFIXES
                          and not f.is_symlink() and f.is_file())


def import_videos(conn, path):
    root, files = _files(Path(path).expanduser().absolute())
    if any(not shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "exiftool")):
        raise ValueError("Video import requires ffmpeg, ffprobe and ExifTool")
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    batch = None
    stats = {"scanned": len(files), "inserted": 0, "duplicate": 0, "keyframes": 0, "analysis_failed": 0}
    for source in files:
        try:
            before = source.stat()
            digest = originals.content_hash(source)
            if conn.execute("SELECT 1 FROM videos WHERE content_hash=?", (digest,)).fetchone():
                stats["duplicate"] += 1
                continue
            w, h, duration = _probe(source)
            tags = _metadata(source, str(source.relative_to(root)), secret)
            frames = _frames(source, duration)
            after = source.stat()
            if not before.st_size or (before.st_ino, before.st_size, before.st_mtime_ns) != (
                    after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError("The video changed during import")
        except (KeyError, TypeError, ValueError, OverflowError, OSError, subprocess.SubprocessError,
                Image.DecompressionBombError):
            stats["analysis_failed"] += 1
            continue
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM videos WHERE content_hash=?", (digest,)).fetchone():
                stats["duplicate"] += 1
                continue
            if batch is None or not conn.execute(
                    "SELECT 1 FROM source_imports WHERE id=? AND kind='videos'", (batch,)).fetchone():
                batch = conn.execute("""INSERT INTO source_imports(kind,scope,source_ref)
                    VALUES ('videos','local video',?)""", (str(root),)).lastrowid
            vid = conn.execute("""INSERT INTO videos(content_hash,source_path,import_id,width,height,duration_ms,
                captured_local,captured_utc,offset_min,precision,time_source,container_created,gps_lat,gps_lon,asset_key)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (digest, str(source), batch, w, h, duration, *tags)).lastrowid
            conn.executemany("INSERT INTO video_frames(video_id,at_ms,jpeg,digest,created_by) VALUES (?,?,?,?,?)",
                             [(vid, *frame, VERSION) for frame in frames])
        stats["inserted"] += 1
        stats["keyframes"] += len(frames)
    return stats


def summaries(conn, ids) -> list[dict]:
    """Resolve private metadata for selected local IDs without loading any frames."""
    if not ids:
        return []
    rows: dict[int, dict] = {r["id"]: dict(r) | {"frames": []} for r in conn.execute("""
        SELECT v.id,captured_local,captured_utc,precision,offset_min,time_source,duration_ms,width,height,
               gps_lat IS NOT NULL AS geotagged,
               EXISTS (SELECT 1 FROM photo_asset_keys p WHERE p.asset_key=v.asset_key) AS has_still
        FROM videos v WHERE v.id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))}
    for video in rows.values():
        if video.pop("has_still"):
            video["ambiguous_pair"] = True
    for row in conn.execute("""
            SELECT p.video_id,p.media_id,m.captured_precision AS precision,
                   CASE WHEN m.captured_precision='day' THEN substr(m.captured_local,1,10)
                        ELSE m.captured_local END AS captured_local,m.captured_offset_min AS offset_min,
                   (SELECT min(visit_id) FROM visit_media WHERE media_id=m.id) AS visit_id
            FROM live_photo_pairs p JOIN media_items m ON p.media_id=m.id
            WHERE p.video_id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),)):
        photo = dict(row)
        video = rows[photo.pop("video_id")]
        video.pop("ambiguous_pair", None)
        video["paired_photo"] = photo
    for vid, ms in conn.execute("""SELECT video_id,at_ms FROM video_frames
            WHERE video_id IN (SELECT value FROM json_each(?)) ORDER BY video_id,at_ms""", (json.dumps(ids),)):
        rows[vid]["frames"].append(ms)
    return [rows[vid] for vid in ids if vid in rows]


def page(conn, params):
    """Newest dated clips first. An unplaced clip is still browsable."""
    if any(k not in {"scope", "offset"} or len(v) != 1 for k, v in params.items()):
        raise ValueError("Invalid video filters")
    scope = params.get("scope", ["all"])[0]
    offset = int(params.get("offset", ["0"])[0])
    if scope not in {"all", "undated"} or not 0 <= offset < 2**63:
        raise ValueError("Invalid video page")
    conn.execute("SAVEPOINT video_page")
    try:
        total, dated = conn.execute("SELECT count(*),count(captured_local) FROM videos").fetchone()
        undated = total - dated
        if scope == "undated":
            total = undated
        ids = [r[0] for r in conn.execute("""
            SELECT id FROM videos WHERE ?='all' OR captured_local IS NULL
            ORDER BY captured_local DESC,id DESC LIMIT 24 OFFSET ?""", (scope, offset))]
        end = offset + len(ids)
        return {"total": total, "undated": undated, "items": summaries(conn, ids),
                "next": end if end < total else None}
    finally:
        conn.execute("RELEASE video_page")


def frame(conn, video_id, at_ms):
    """Read only a stored, stripped keyframe. Never try to reopen a movie."""
    row = conn.execute("""SELECT jpeg,digest FROM video_frames
                          WHERE video_id=? AND at_ms=? AND typeof(jpeg)='blob' AND length(jpeg)<=4194304""",
                       (video_id, at_ms)).fetchone()
    if not row or hashlib.sha256(row[0]).hexdigest() != row[1]:
        return None
    return row[0] if images.jpeg_stream_status(BytesIO(row[0]), 1024) == "ok" else None
