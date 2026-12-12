"""Owner trip names. Never use temporary visit or trip IDs as durable anchors."""

from collections import defaultdict
import hmac
import json
import re


class StaleTrip(Exception):
    """An old tab, a changed group or another answer invalidated the edit."""


def _groups(conn, trip_id=None):
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    sql = """SELECT tv.trip_id,vm.media_id FROM trip_visits tv
             JOIN visit_media vm ON vm.visit_id=tv.visit_id"""
    if trip_id is not None:
        sql += " WHERE tv.trip_id=?"
    members = defaultdict(set)
    for tid, mid in conn.execute(sql, (trip_id,) if trip_id is not None else ()):
        members[tid].add(mid)
    for tid, ids in members.items():
        payload = json.dumps(sorted(ids), separators=(",", ":"))
        key = hmac.digest(secret, b"trip-name:" + payload.encode(), "sha256").hex()
        yield tid, key, payload


def _title(trip_id, key, suggested, row):
    override = row["name"] if row else None
    return {"trip_id": trip_id, "key": key, "revision": row["id"] if row else 0,
            "name": override or suggested, "suggested": suggested,
            "source": "owner" if override else "inferred" if suggested else "unknown"}


def titles(conn, trip_id=None):
    """Read inside the caller's transaction. A trip without photos cannot be renamed."""
    names = dict(conn.execute("SELECT id,name FROM trips"))
    saved = {r["trip_key"]: r for r in conn.execute("SELECT trip_key,id,name FROM latest_trip_names")}
    return {tid: _title(tid, key, names[tid], saved.get(key))
            for tid, key, _ in _groups(conn, trip_id)}


def by_key(conn, key):
    """Resolve the exact membership supplied by a previous owner lookup."""
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Invalid trip key")
    title = next((t for t in titles(conn).values() if t["key"] == key), None)
    if not title:
        raise LookupError("This trip changed. Reopen Trips to choose its current stops.")
    return title


def detached(conn, current):
    """Make unmatched owner names visible and clearable after splitting or merging trips."""
    keys = {t["key"] for t in current.values()}
    return [dict(row) for row in conn.execute("""
        SELECT trip_key AS key,id AS revision,name,json_array_length(media_ids_json) AS photos
        FROM latest_trip_names WHERE name IS NOT NULL ORDER BY id DESC""") if row["key"] not in keys]


def rename(conn, trip_id, key, revision, name):
    """Append an edit. Explicit null restores the current inferred suggestion."""
    if name is not None:
        if not isinstance(name, str) or not name.isprintable() or not name.strip() or len(name) > 160:
            raise ValueError("Enter a trip name of up to 160 printable characters.")
        name = name.strip()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM latest_trip_names WHERE trip_key=?", (key,)).fetchone()
        if type(revision) is not int or revision != (row["id"] if row else 0):
            raise StaleTrip
        if trip_id is None:
            if name is not None or not row or not row["name"] or any(k == key for _, k, _ in _groups(conn)):
                raise StaleTrip
            conn.execute("INSERT INTO trip_names(trip_key,media_ids_json,name) VALUES (?,?,NULL)",
                         (key, row["media_ids_json"]))
            return {"cleared": True}
        group = next(_groups(conn, trip_id), None)
        if group is None or key != group[1]:
            raise StaleTrip
        if name != (row["name"] if row else None):
            conn.execute("INSERT INTO trip_names(trip_key,media_ids_json,name) VALUES (?,?,?)",
                         (key, group[2], name))
        return titles(conn, trip_id)[trip_id]
