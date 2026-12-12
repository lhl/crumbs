"""The owner's current location (AUDIT BUG-21).

`POST /v1/current` from the owner's device used to set an in-memory global:
lost on restart, and there was no record of it. Each post is now an
observed `location_records` row (source ``owner-device``, under one
``device`` import), so it survives restarts, and stays, home detection,
and timezone checks can use it like any other track point. The current
location is simply the newest such row.
"""

from datetime import datetime, timezone

SOURCE = "owner-device"


def _import_id(conn) -> int:
    row = conn.execute("SELECT id FROM source_imports WHERE kind = 'device' AND source_ref = 'api:/v1/current'").fetchone()
    if row:
        return row[0]
    return conn.execute(
        "INSERT INTO source_imports (kind, scope, source_ref) VALUES ('device', ?, 'api:/v1/current')",
        ("owner device locations posted to the local API",)).lastrowid


def record(conn, lat: float, lon: float, accuracy_m: float | None = None, now: datetime | None = None) -> str:
    """Store one posted location; returns its UTC time (ISO, 'Z')."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    with conn:
        # Select the device import and write the point under one lock.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT OR IGNORE INTO location_records (source, recorded_at, ts_ms, lat, lon, accuracy_m, import_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (SOURCE, now.strftime("%Y-%m-%d %H:%M:%S"), int(now.timestamp() * 1000), lat, lon, accuracy_m,
             _import_id(conn)))
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def latest(conn, now: datetime | None = None) -> dict | None:
    """{lat, lon, as_of (UTC ISO 'Z'), age_s} of the newest posted location, or None."""
    row = conn.execute(
        "SELECT lat, lon, ts_ms FROM location_records WHERE source = ? ORDER BY ts_ms DESC, id DESC LIMIT 1", (SOURCE,)).fetchone()
    if row is None:
        return None
    at = datetime.fromtimestamp(row[2] / 1000, tz=timezone.utc)
    age = ((now or datetime.now(timezone.utc)) - at).total_seconds()
    return {"lat": row[0], "lon": row[1], "as_of": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "age_s": round(age)}
