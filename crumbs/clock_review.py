"""Owner-supplied offsets for single photos. Never use them as anchors for other clocks."""
import hmac
import json
from datetime import datetime, timedelta

from . import pipeline, runs, tz


class StaleClock(Exception):
    """The photo, offset evidence or latest decision changed since display."""


def _read(conn, media_id):
    r = conn.execute("""
        SELECT m.id,m.content_hash,m.captured_precision,m.captured_local,m.captured_offset_min,
               t.offset_min,t.tz_source,t.utc,a.offset_min AS estimate,a.method,
               e.id AS revision,e.offset_min AS saved,e.captured_local AS saved_time
        FROM media_items m
        LEFT JOIN (SELECT * FROM current_media_time WHERE media_id=?1) t ON t.media_id=m.id
        LEFT JOIN tz_estimates a ON a.media_id=m.id AND a.created_by=?2
        LEFT JOIN current_clock_edits e ON e.media_id=m.id WHERE m.id=?1""", (media_id, tz.ALGO)).fetchone()
    if not r:
        raise LookupError
    path = next(entry[2] for entry in conn.execute("PRAGMA database_list") if entry[1] == "main")
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    payload = json.dumps(["camera-offset", path, tuple(r)], separators=(",", ":")).encode()
    key = hmac.digest(secret, payload, "sha256").hex()
    timed = r["captured_precision"] == "second" and bool(r["captured_local"])
    return {"key": key, "media_id": media_id, "local": r["captured_local"] if timed else None,
            "editable": timed and r["captured_offset_min"] is None,
            "offset_min": r["offset_min"], "source": r["tz_source"], "utc": r["utc"],
            "automatic_offset_min": r["estimate"], "method": r["method"],
            "saved_offset_min": r["saved"], "saved_local": r["saved_time"] if r["saved"] is not None else None}


def read(conn, media_id):
    conn.execute("SAVEPOINT clock_review")
    try:
        return _read(conn, media_id)
    finally:
        conn.execute("RELEASE clock_review")


def change(conn, media_id, key, offset_min):
    """Publish the correction and all dependent stages together, with no model calls."""
    with runs.atomic(conn) as batch:
        try:
            form = _read(batch, media_id)
        except LookupError:
            raise StaleClock from None
        if not hmac.compare_digest(key, form["key"]) or offset_min == form["saved_offset_min"]:
            raise StaleClock
        if offset_min is None:
            local = form["saved_local"]
        else:
            if not form["editable"] or type(offset_min) is not int or not -720 <= offset_min <= 840:
                raise StaleClock
            local = form["local"]
            try:
                _ = datetime.fromisoformat(local) - timedelta(minutes=offset_min)
            except (ValueError, OverflowError):
                raise StaleClock from None
        batch.execute("INSERT INTO photo_clock_edits(media_id,captured_local,offset_min) VALUES(?,?,?)",
                      (media_id, local, offset_min))
        completed = pipeline.run(batch, inference=False)
        return {"clock": _read(batch, media_id), "completed": list(completed)}
