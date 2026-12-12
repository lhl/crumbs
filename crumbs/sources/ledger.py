"""Source batches without file paths, free-form scopes, payloads or provider IDs."""

import json

from . import SOURCES

PAGE = 20
BY_KIND = {kind: source for source in SOURCES for kind in source.kinds}
# Each relation keeps the ID of the batch that first persisted the row.
RELATIONS = {
    "photos": "media_items",
    "videos": "videos",
    "alternate_paths": "media_locations",
    "gps_points": "location_records",
    "timeline_estimates": "timeline_visits",
    "checkin_versions": "checkin_observations",
    "plan_versions": "itinerary_observations",
    "flight_versions": "flight_observations",
    "place_credits": "place_sources",
    "scans": "region_scans",
    "boxes": "regions JOIN region_scans ON scan_id=region_scans.id",
}


def _title(kind, method):
    if kind == "foursquare":
        return {"live": "Foursquare sync", "earlier": "Foursquare historical file",
                "swarm": "Swarm personal download"}.get(method, "Foursquare file")
    if kind in ("photo-locations", "osm-extract", "overture"):
        return {"photo-locations": "Relocated photos", "osm-extract": "OSM extract", "overture": "Overture"}[kind]
    return BY_KIND[kind].title if kind in BY_KIND else "Other source"


def read(conn, source=None, before=None, *, limit: int | None = PAGE):
    if limit is not None and limit < 1:
        raise ValueError("Invalid import limit")
    if before is not None and not 0 < before < 2**63:
        raise ValueError("Invalid import cursor")
    kinds = [k for k, s in BY_KIND.items() if s.key == source]
    if source is not None and not kinds:
        raise ValueError("Unknown import source")
    conn.execute("SAVEPOINT import_ledger")
    try:
        return _read(conn, kinds, before, limit)
    finally:
        conn.execute("RELEASE import_ledger")


class MissingBatch(ValueError):
    """The import is absent or was already removed."""


def batch(conn, batch_id):
    rows = _read(conn, [], None, 1, batch_id)
    if not rows["items"]:
        raise MissingBatch("Import not found")
    return rows["items"][0]


def _read(conn, kinds, before, limit, batch_id=None):
    rows = conn.execute("""
        SELECT id,kind,datetime(imported_at),CASE
            WHEN source_ref='users/self/checkins' THEN 'live'
            WHEN source_ref LIKE 'swarm:sha256:%' THEN 'swarm'
            WHEN source_ref LIKE 'historical:sha256:%' THEN 'earlier' END
        FROM source_imports WHERE kind!='removed' AND (? IS NULL OR id=?) AND (? IS NULL OR id<?)
          AND (?=0 OR kind IN (SELECT value FROM json_each(?)))
        ORDER BY id DESC LIMIT ?""", (batch_id, batch_id, before, before, len(kinds), json.dumps(kinds),
                                     limit + 1 if limit is not None else -1)).fetchall()
    batches = {
        i: {"id": i, "source": BY_KIND[kind].key if kind in BY_KIND else "other",
            "title": _title(kind, method), "started_utc": started, "retained": {},
            "events": 0, "undated": 0, "first_day": None, "last_day": None}
        for i, kind, started, method in rows[:limit]}
    if batches:
        ids = json.dumps(list(batches))
        for label, table in RELATIONS.items():
            for i, count in conn.execute(f"""SELECT import_id,count(*) FROM {table}
                    WHERE import_id IN (SELECT value FROM json_each(?)) GROUP BY import_id""", (ids,)):
                batches[i]["retained"][label] = count
        for i, n, missing, first, last in conn.execute("""
                SELECT import_id,count(*),count(*)-count(date(day)),min(date(day)),max(date(day))
                FROM source_events WHERE import_id IN (SELECT value FROM json_each(?))
                GROUP BY import_id""", (ids,)):
            batches[i].update(events=n, undated=missing, first_day=first, last_day=last)
    more = len(rows) > len(batches)
    return {"items": list(batches.values()), "next_before": rows[-2][0] if more else None}
