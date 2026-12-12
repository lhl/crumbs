"""Place registry + visit triangulation (REC-07), with an area-keyed cache.

Two stages, split so that only one of them ever touches the network:

1. `fetch_places(conn, ...)` (CLI `places-fetch`, **opt-in online**): asks
   OpenStreetMap's Overpass API for named food/drink places in every
   ~1 km grid cell (0.01 deg) around food visits that has not been fetched
   before, and records each fetched cell in `place_fetch_cells`. Overpass
   sees the cell bounding boxes queried (areas, not photos or history).
   Once a cell is cached it is never queried again, so regrouping or
   re-running never needs the network (AUDIT BUG-02 / REF-12).
2. `build_candidates(conn, ...)` (CLI `candidates`, offline): for every
   GPS-bearing food visit, ranked PlaceCandidates from cached places within
   the radius. Pure function of the current visits and the cache, so it is
   re-run after every regroup.

Evidence discipline (PLAN section 4, use case 8): GPS proximity only ever
creates *candidates* with their distance shown; confirmation needs a
check-in, a signage-text match, or the user.

Places cached before the cell table existed came from 300 m circles around
earlier visits; they stay in the registry and feed candidates, but their
cells count as unfetched until fetched by cell. The offline importer reads OSM regional extracts and Overture Places
without sending any coordinates off the machine.
"""

import json
import time
import urllib.parse
import urllib.request
from typing import Literal

from .geo import angular_radius, cell as grid_cell, haversine_m, search_point, windows
from .names import alternate_names

# Public Overpass instances rate-limit and 504 under load; rotate + retry.
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.nchc.org.tw/api/interpreter",
]
AMENITIES = "restaurant|cafe|bar|fast_food|food_court|pub|bakery|ice_cream|biergarten"
CELL_DEG = 0.01
SOURCE = "osm-overpass"
Sector = Literal["food", "lodging", "transport", "attraction", "shop"]
ALGO = "places-v2(cached-gps)"
LEGACY_ALGOS = ("places-v1(overpass)",)


# -- grid cells ---------------------------------------------------------------

def cell_of(lat: float, lon: float) -> tuple[int, int]:
    """Canonical cell for a point, including both ends of the date line."""
    i, j = grid_cell(lat, lon, CELL_DEG)
    return min(i, 8999), (j + 18000) % 36000 - 18000


def cell_key(cell: tuple[int, int]) -> str:
    return f"{cell[0]}:{cell[1]}"


def cell_bbox(cell: tuple[int, int]) -> tuple[float, float, float, float]:
    """(south, west, north, east) of a cell."""
    s, w = cell[0] * CELL_DEG, cell[1] * CELL_DEG
    return round(s, 6), round(w, 6), round(s + CELL_DEG, 6), round(w + CELL_DEG, 6)


def cells_around(lat: float, lon: float, radius_m: float) -> set[tuple[int, int]]:
    """Every cell that intersects the bounding box of a circle."""
    dlat, dlon = angular_radius(lat, radius_m)
    # Keep the raw interval until enumeration, even when it crosses the seam.
    i0, j0 = grid_cell(lat - dlat, lon - dlon, CELL_DEG)
    i1, j1 = grid_cell(lat + dlat, lon + dlon, CELL_DEG)
    return {(i, (j + 18000) % 36000 - 18000) for i in range(max(-9000, i0), min(8999, i1) + 1)
            for j in range(j0, j1 + 1)}


# -- online fetch (opt-in) --------------------------------------------------------

def _overpass(ql: str) -> dict:
    last_err = None
    for attempt in range(3 * len(OVERPASS_URLS)):
        url = OVERPASS_URLS[attempt % len(OVERPASS_URLS)]
        req = urllib.request.Request(
            url,
            data=urllib.parse.urlencode({"data": ql}).encode(),
            headers={"User-Agent": "crumbs/0.1 (local place-registry cache)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except Exception as e:  # 504/429/timeout: back off and try the next mirror
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"all Overpass mirrors failed: {last_err}")


def _elements(data: dict) -> list[dict]:
    out = []
    for el in data.get("elements", []):
        plat = el.get("lat", (el.get("center") or {}).get("lat"))
        plon = el.get("lon", (el.get("center") or {}).get("lon"))
        tags = el.get("tags", {})
        if plat is None or plon is None or not tags.get("name"):
            continue
        out.append({
            "external_id": f"osm:{el['type']}/{el['id']}",
            "name": tags["name"], "kind": tags.get("amenity"),
            "cuisine": tags.get("cuisine"), "lat": plat, "lon": plon,
            "names": alternate_names(tags),
        })
    return out


def overpass_bbox(s: float, w: float, n: float, e: float) -> list[dict]:
    """Named food/drink places inside a bounding box."""
    bb = f"{s},{w},{n},{e}"
    ql = (f"[out:json][timeout:60];"
          f'(node["amenity"~"{AMENITIES}"]["name"]({bb});'
          f'way["amenity"~"{AMENITIES}"]["name"]({bb}););'
          f"out center;")
    return _elements(_overpass(ql))


def food_visits(conn):
    return conn.execute(
        """SELECT v.id, v.center_lat, v.center_lon FROM visits v
           WHERE v.center_lat IS NOT NULL AND EXISTS (
             SELECT 1 FROM visit_media vm JOIN current_classification c ON c.media_id = vm.media_id
             WHERE vm.visit_id = v.id
               AND json_extract(c.labels_json, '$.category') = 'food')
           ORDER BY v.started_at"""
    ).fetchall()


def _fetched_cells(conn, source: str = SOURCE) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT cell FROM place_fetch_cells WHERE source IN (?, 'osm-extract', 'overture')", (source,))}


def needed_cells(conn, radius_m: int = 300) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """(cells around food visits, those not fetched yet)."""
    need: set[tuple[int, int]] = set()
    for v in food_visits(conn):
        need |= cells_around(v["center_lat"], v["center_lon"], radius_m)
    done = _fetched_cells(conn)
    return need, {c for c in need if cell_key(c) not in done}


def remember_listing(conn, place_id, batch_id, fields):
    # Zero is the previously cached listing when it came from no file import.
    conn.execute("""INSERT INTO place_snapshots
        (place_id,batch_id,name,kind,cuisine,lat,lon,names_json,sector,source)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(place_id,batch_id) DO UPDATE SET
            name=excluded.name,kind=excluded.kind,cuisine=excluded.cuisine,
            lat=excluded.lat,lon=excluded.lon,names_json=excluded.names_json,
            sector=excluded.sector,source=excluded.source
        WHERE (name,kind,cuisine,lat,lon,names_json,sector,source)
           IS NOT (excluded.name,excluded.kind,excluded.cuisine,excluded.lat,excluded.lon,
                   excluded.names_json,excluded.sector,excluded.source)""", (place_id, batch_id, *fields))


def fetch_places(conn, radius_m: int = 300, pause_s: float = 1.1, fetcher=overpass_bbox, limit=None) -> dict:
    """Online, opt-in: fetch every not-yet-cached cell around food visits."""
    need, missing = needed_cells(conn, radius_m)
    todo = sorted(missing)[:limit] if limit else sorted(missing)
    stats = {"cells_needed": len(need), "cells_cached": len(need) - len(missing),
             "cells_fetched": 0, "places_seen": 0, "places_new": 0, "failed": 0}
    for cell in todo:
        try:
            found = fetcher(*cell_bbox(cell))
        except Exception as e:
            stats["failed"] += 1
            print(f"cell {cell_key(cell)}: FAILED {e}", flush=True)
            time.sleep(pause_s)
            continue
        with conn:
            for p in found:
                names = json.dumps(p.get("names") or [], ensure_ascii=False)
                cur = conn.execute(
                    "INSERT OR IGNORE INTO places (id, external_id, name, kind, cuisine, lat, lon, source, names_json) "
                    "VALUES ((SELECT last_id+1 FROM place_sequence), ?, ?, ?, ?, ?, ?, ?, ?)",
                    (p["external_id"], p["name"], p["kind"], p["cuisine"], p["lat"], p["lon"], SOURCE, names))
                stats["places_new"] += cur.rowcount
                if not cur.rowcount:
                    # A covered cell must still have its online results after the
                    # overlapping file disappears. Keep those fields separately.
                    row = conn.execute("SELECT id,source FROM places WHERE external_id=?", (p["external_id"],)).fetchone()
                    if row and row["source"] == "osm-extract":
                        remember_listing(conn, row["id"], 0, (p["name"], p["kind"], p["cuisine"],
                                         p["lat"], p["lon"], names, "food", SOURCE))
                        continue
                    conn.execute("UPDATE places SET names_json=? WHERE external_id=? AND source=? AND names_json IS NOT ?",
                                 (names, p["external_id"], SOURCE, names))
            conn.execute(
                "INSERT OR REPLACE INTO place_fetch_cells (cell, source, places_found) VALUES (?, ?, ?)",
                (cell_key(cell), SOURCE, len(found)))
        stats["cells_fetched"] += 1
        stats["places_seen"] += len(found)
        print(f"cell {cell_key(cell)}: {len(found)} places", flush=True)
        time.sleep(pause_s)
    stats["cells_still_missing"] = len(missing) - stats["cells_fetched"]
    return stats


# -- offline candidates ---------------------------------------------------------

def _within(conn, lat, lon, radius_m, kind=None, *, minimal=False, approximate=False, sectors=()):
    """Use disjoint index windows, then the exact spherical distance."""
    fields = "p.id,p.name,p.lat,p.lon" if minimal else "p.*"
    lat, lon = search_point(lat, lon, approximate)
    filters, params = "", []
    if kind is not None:
        filters += " AND p.kind=?"
        params.append(kind)
    if sectors:
        filters += " AND p.sector IN (" + ",".join("?" for _ in sectors) + ")"
        params.extend(sectors)
    for bounds in windows(lat, lon, radius_m, approximate=approximate):
        for r in conn.execute(
                f"""SELECT {fields} FROM place_bounds b JOIN places p ON p.id=b.id
                    WHERE b.north >= ? AND b.south <= ? AND b.east >= ? AND b.west <= ?{filters}""",
                (*bounds, *params)):
            d = haversine_m(lat, lon, *search_point(r["lat"], r["lon"], approximate))
            if d <= radius_m:
                yield d, r


def nearest_name(conn, lat, lon):
    """Return the nearest named place and exact distance within 50 km for the labeler."""
    for radius in (100, 1000, 10000, 50000):
        found = min(_within(conn, lat, lon, radius, minimal=True),
                    key=lambda hit: (hit[0], hit[1]["id"]), default=None)
        if found:
            return found[1]["name"], found[0]
    return None


def places_within(conn, lat: float, lon: float, radius_m: float, kind: str | None = None,
                  *, approximate=False, sectors=()) -> list[dict]:
    out = [{**dict(r), "distance_m": round(d, 1)}
           for d, r in _within(conn, lat, lon, radius_m, kind, approximate=approximate, sectors=sectors)]
    return sorted(out, key=lambda x: (x["distance_m"], x["id"]))


def build_candidates(conn, radius_m: int = 300) -> dict:
    """Offline: rebuild every place candidate for the current visits from the
    cache: GPS proximity for food visits, and sign-text matches (signage.py)
    for any visit holding a photo whose read name matched a nearby place."""
    from . import runs, signage

    with runs.run(conn, "candidates", f"{ALGO}+{signage.ALGO}", {"radius_m": radius_m}) as r:
        r.stats = _gps_candidates(conn, radius_m)
        r.stats.update(signage.match_photos(conn))
        r.stats["signage_candidates"] = signage.project_onto_visits(conn)
    return r.stats


def _gps_candidates(conn, radius_m: int) -> dict:
    conn.execute("DELETE FROM visit_place_candidates WHERE created_by IN (?, ?)", (ALGO, *LEGACY_ALGOS))
    return _add_gps(conn, radius_m, food_visits(conn))


def add_stop_candidates(conn, visit_ids):
    """Newly split or joined stops have no candidates. Their photos and the directory are unchanged."""
    from . import runs, signage

    with runs.run(conn, "candidates", f"{ALGO}+{signage.ALGO}", {"radius_m": 300, "edit": True}) as r:
        r.stats = _add_gps(conn, 300, [v for v in food_visits(conn) if v["id"] in visit_ids])
        r.stats["signage_candidates"] = signage.add_to_visits(conn, visit_ids)
    return r.stats


def _add_gps(conn, radius_m, visits):
    done = _fetched_cells(conn)
    stats = {"food_visits": len(visits), "visits_with_candidates": 0, "candidates": 0,
             "visits_in_unfetched_cells": 0}
    for v in visits:
        if any(cell_key(c) not in done for c in cells_around(v["center_lat"], v["center_lon"], radius_m)):
            stats["visits_in_unfetched_cells"] += 1
        # Keep the public distance and tie order without decoding every name
        # variant and provider field for each nearby venue at every stop.
        nearby = _within(conn, v["center_lat"], v["center_lon"], radius_m, minimal=True, sectors=("food",))
        found = sorted((round(d, 1), row["id"]) for d, row in nearby)
        if found:
            conn.executemany(
                "INSERT OR IGNORE INTO visit_place_candidates (visit_id, place_id, distance_m, evidence, score, created_by) "
                "VALUES (?, ?, ?, 'gps', ?, ?)",
                ((v["id"], pid, d, round(1.0 / (1.0 + d / 100.0), 4), ALGO) for d, pid in found))
            stats["visits_with_candidates"] += 1
            stats["candidates"] += len(found)
    return stats


def nearby(conn, lat: float, lon: float, radius_m: int = 500, kind: str | None = None, *,
           approximate=False, sector: Sector | None = None) -> list[dict]:
    return places_within(conn, lat, lon, radius_m, kind, approximate=approximate, sectors=(sector,) if sector else ())


def search_name(conn, text: str, sector: Sector | None = None, *, count=False):
    where = "WHERE name LIKE ? AND (? IS NULL OR sector=?)"
    params = (f"%{text}%", sector, sector)
    if count:
        return conn.execute(f"SELECT count(*) FROM places {where}", params).fetchone()[0]
    return [dict(r) for r in conn.execute(f"SELECT * FROM places {where} ORDER BY name,id LIMIT 30", params)]
