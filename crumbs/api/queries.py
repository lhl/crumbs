"""Synchronous SQLite queries shared by API workers."""

import json
import threading

from .. import current
from ..geo import visits_within
from ..places import nearby as places_nearby, search_name
from . import contract


def _place_row(place, tier):
    if tier >= 2:
        return place
    keep = ("id", "name", "kind", "cuisine", "source", "provenance", "sector", "distance_m")
    return {k: place[k] for k in keep if k in place} | {
        "lat": _round(place["lat"], tier),
        "lon": _round(place["lon"], tier),
    }


def _round(coord, tier):
    return coord if tier >= 2 or coord is None else round(coord, 2)


def _media_row(r, tier):
    d = {
        "media_id": r["id"],
        "captured_at": r["captured_at"],
        "lat": _round(r["gps_lat"], tier),
        "lon": _round(r["gps_lon"], tier),
        "category": r["category"],
        "evidence_types": json.loads(r["evidence_types"]) if r["evidence_types"] else [],
    }
    if tier >= 2:
        d["rel_path"] = r["rel_path"]
    return d


def location_age(conn) -> dict:
    """When the owner's device last posted its location (UTC), so a caller can
    flag stale 'around here' answers. Persisted: see current.py."""
    cur = current.latest(conn)
    return {"as_of": cur["as_of"], "age_s": cur["age_s"]} if cur else {"as_of": None, "age_s": None}


class MapData:
    """One cache per server, invalidated by revision and selected evidence."""

    def __init__(self):
        self.cache = {}
        self.lock = threading.Lock()

    def read(self, conn):
        return _map(conn, self.cache, self.lock)


def _map(conn, map_cache, map_lock):
    """Photo points + visits + trips for the PWA map (owner only), the
    same shape as `crumbs export-spike`. Cached until the store changes."""
    from .. import trip_names
    from ..export_spike import export_geojson

    with map_lock:
        # Read the revision vector, features and summaries in one snapshot.
        conn.execute("SAVEPOINT map_read")
        try:
            revisions = tuple(
                conn.execute(
                    """SELECT dataset, revision FROM revisions WHERE dataset IN
                   ('media_items','tz_estimates','photo_clock_edits','classifications','visits',
                    'visit_media','trips','trip_visits','trip_names') ORDER BY dataset"""
                )
            )
            view = conn.execute("SELECT sql FROM sqlite_temp_master WHERE name='current_classification'").fetchone()
            key = (revisions, view)
            if key not in map_cache:
                data = export_geojson(conn)
                titles = trip_names.titles(conn)
                for trip in data["trips"]:
                    if title := titles.get(trip["id"]):
                        trip.update(name=title["name"], name_source=title["source"], name_key=title["key"])
                body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
                map_cache.clear()
                map_cache[key] = body
            return map_cache[key]
        finally:
            conn.execute("RELEASE map_read")


def search(conn, text, cat, limit, tier):
    limit = min(limit, 100)
    rows = conn.execute(
        """SELECT m.id, m.rel_path, m.captured_local AS captured_at, m.gps_lat, m.gps_lon,
                  json_extract(c.labels_json, '$.category') AS category,
                  json_extract(c.labels_json, '$.evidence_types') AS evidence_types,
                  e.data_json AS extraction
           FROM media_items m
           LEFT JOIN current_classification c ON c.media_id = m.id
           LEFT JOIN current_extraction e ON e.media_id = m.id
           ORDER BY m.captured_local"""
    )
    out, total = [], 0
    for r in rows:
        if cat and r["category"] != cat:
            continue
        if text:
            hay = " ".join(filter(None, [r["rel_path"] if tier >= 2 else "", r["extraction"]])).lower()
            if text.lower() not in hay:
                continue
        total += 1
        if tier:
            out.append(_media_row(r, tier))
            if len(out) == limit:
                break
    return {"results": out} if tier else {"count": total}


def nearby(conn, near, lat, lon, radius, kind, tier, sector=None):
    if near == "current":
        here = current.latest(conn)
        if here is None:
            return {"error": "current location not set (owner device posts /v1/current)"}
        # Distance fields should not disclose more precision than the center.
        lat, lon = _round(here["lat"], tier), _round(here["lon"], tier)
    else:
        lat, lon = coordinates(lat, lon)
    if lat is None or lon is None:
        return {"error": "current location unavailable"}
    places = places_nearby(conn, lat, lon, radius, kind, approximate=tier < 2, sector=sector)
    if tier == 0:
        return {"count": len(places)}
    places = [_place_row(p, tier) for p in places]
    here = location_age(conn) if near == "current" else None
    return {"places": places, "current_location_at": here["as_of"] if here else None, "current_location": here}


def coordinates(lat, lon):
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("coordinates out of range")
    return lat, lon


def _fields(row, tier, fields):
    return dict(row) if tier >= 2 else {k: row[k] for k in fields}


def _visit_row(v, tier):
    d = _fields(v, tier, contract.Visit.model_fields)
    d["center_lat"], d["center_lon"] = _round(d["center_lat"], tier), _round(d["center_lon"], tier)
    return d


def visits(conn, frm, to, tier):
    rows = conn.execute("SELECT * FROM visits ORDER BY started_at").fetchall()
    out = []
    for v in rows:
        if frm and (not v["ended_at"] or v["ended_at"][: len(frm)] < frm):
            continue
        if to and (not v["started_at"] or v["started_at"][: len(to)] > to):
            continue
        out.append(_visit_row(v, tier))
    return {"count": len(out)} if tier == 0 else {"visits": out}


def visit(conn, visit_id, tier):
    v = conn.execute("SELECT * FROM visits WHERE id = ?", (visit_id,)).fetchone()
    if v is None:
        return {"error": "no such visit"}
    photos = conn.execute(
        """SELECT m.id, m.rel_path, m.captured_local AS captured_at, m.gps_lat, m.gps_lon,
                  json_extract(c.labels_json, '$.category') AS category,
                  json_extract(c.labels_json, '$.evidence_types') AS evidence_types
           FROM visit_media vm JOIN media_items m ON m.id = vm.media_id
           LEFT JOIN current_classification c ON c.media_id = m.id
           WHERE vm.visit_id = ? ORDER BY m.captured_local""",
        (visit_id,),
    ).fetchall()
    cands = conn.execute(
        """SELECT p.name, p.kind, p.cuisine, vc.distance_m, vc.evidence, vc.status
           FROM visit_place_candidates vc JOIN places p ON p.id = vc.place_id
           WHERE vc.visit_id = ? ORDER BY vc.distance_m LIMIT 15""",
        (visit_id,),
    ).fetchall()
    stays = conn.execute(
        "SELECT stay_id, center_distance_m, time_relation FROM visit_stays WHERE visit_id = ?", (visit_id,)
    ).fetchall()
    # These are stored distances from the unrounded stop, unlike distances
    # computed between approximate points in the nearby and anchor queries.
    return {
        "visit": _visit_row(v, tier),
        "photos": [_media_row(r, tier) for r in photos],
        "place_candidates": [_fields(c, tier, contract.PlaceCandidate.model_fields) for c in cands],
        "stay_matches": [_fields(s, tier, contract.DwellMatch.model_fields) for s in stays],
    }


def anchor(conn, name, lat, lon, frm, to, radius, tier):
    if name:
        hits = search_name(conn, name)
        if not hits:
            return {"error": f"no cached place matching {name!r}; run places-fetch for that area or pass lat/lon"}
        anchor = hits[0]
        lat, lon = anchor["lat"], anchor["lon"]
    else:
        lat, lon = coordinates(lat, lon)
        anchor = {"name": "coordinate anchor", "lat": lat, "lon": lon}
    visits, total = [], 0
    for d, v in visits_within(conn, lat, lon, radius, approximate=tier < 2):
        if not v["started_at"] or not v["ended_at"]:
            continue
        if not (frm <= v["started_at"][:10] and v["ended_at"][:10] <= to):
            continue
        total += 1
        if tier == 0:
            continue
        cands = conn.execute(
            """SELECT p.name, p.kind, vc.distance_m, vc.evidence FROM visit_place_candidates vc
               JOIN places p ON p.id = vc.place_id WHERE vc.visit_id = ? ORDER BY vc.distance_m LIMIT 5""",
            (v["id"],),
        ).fetchall()
        cats = conn.execute(
            """SELECT json_extract(c.labels_json, '$.category') AS cat, COUNT(*) AS n
               FROM visit_media vm JOIN current_classification c ON c.media_id = vm.media_id
               WHERE vm.visit_id = ? GROUP BY cat""",
            (v["id"],),
        ).fetchall()
        visits.append(
            {
                "visit_id": v["id"],
                "started_at": v["started_at"],
                "ended_at": v["ended_at"],
                "distance_to_anchor_m": round(d) if tier == 2 else round(d, -3),
                "photo_count": v["photo_count"],
                "categories": {r["cat"]: r["n"] for r in cats},
                "candidates": [_fields(c, tier, ("name", "kind", "evidence")) for c in cands],
            }
        )
    if tier == 0:
        return {"visit_count": total}
    return {
        "anchor": _place_row(anchor, tier),
        "radius_m": radius,
        "window": [frm, to],
        "visits": visits,
        "visit_count": len(visits),
    }


def places(conn, name, tier, sector=None):
    if tier == 0:
        return {"count": search_name(conn, name, sector, count=True)}
    return {"places": [_place_row(p, tier) for p in search_name(conn, name, sector)]}
