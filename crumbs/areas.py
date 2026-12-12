"""Offline approximate areas for Ask. Never send the archive's area list to a model.

The nearest GeoNames town supplies a region and country, with distant
fixes omitted. Larger cities have overlapping catchments, so a stop can
be found by both a neighborhood and its metro. These are search hints,
not municipal boundaries or venue identities.
"""

from collections import defaultdict
from functools import lru_cache
import math
import threading
import unicodedata

from . import geo


class AmbiguousArea(ValueError):
    """Several regions match the same name."""


def _key(value):
    # Preserve non-Latin combining marks (e.g. Japanese voicing marks).
    folded = []
    for char in unicodedata.normalize("NFKC", value).casefold():
        if unicodedata.name(char, "").startswith("LATIN"):
            char = unicodedata.normalize("NFD", char)[0]
        folded.append(char if unicodedata.category(char)[0] in "LMN" else " ")
    return " ".join("".join(folded).split())


def _radius(population):
    for threshold, radius in ((5_000_000, 25), (1_000_000, 15), (500_000, 12), (100_000, 8)):
        if population >= threshold:
            return radius * 1000
    return 3000


@lru_cache(maxsize=1)
def _world():
    import geonamescache

    source = geonamescache.GeonamesCache()
    grid = defaultdict(list)
    for town in source.get_cities().values():
        grid[geo.cell(town["latitude"], town["longitude"], 1)].append(town)
    return source.get_countries(), grid


def _nearby(lat, lon, cc, grid):
    dy, dx = geo.angular_radius(lat, 25000)
    for i in range(math.floor(lat - dy), math.floor(lat + dy) + 1):
        for j in range(math.floor(lon - dx), math.floor(lon + dx) + 1):
            for town in grid.get((i, (j + 180) % 360 - 180), ()):
                if town["countrycode"] != cc:
                    continue
                dist = geo.haversine_m(lat, lon, town["latitude"], town["longitude"])
                if dist <= _radius(town["population"]):
                    yield town


@lru_cache(maxsize=3)
def _index(centers):
    # The cache key includes all inputs, including coordinates. A regroup or
    # another store with reused IDs cannot return stale membership.
    countries, grid = _world()
    entries = defaultdict(set)
    aliases = defaultdict(set)
    cities = {}
    for vid, lat, lon in centers:
        hit = geo.locate(lat, lon)
        if not hit or hit["distance_m"] > 40000:
            continue
        cc, region = hit["country_code"], hit["region"] or ""
        country = countries.get(cc, {}).get("name") or hit["country"]
        country_id = ("country", country, cc, "")
        entries[country_id].add(vid)
        aliases[country_id].update((cc, hit["country"], countries.get(cc, {}).get("iso3", "")))
        if region:
            entries["region", region, cc, region].add(vid)
        if hit["city"] and hit["distance_m"] <= 15000:
            entries["city", hit["city"], cc, region].add(vid)
        for town in _nearby(lat, lon, cc, grid):
            uid = town["geonameid"]
            if uid not in cities:
                center = geo.locate(town["latitude"], town["longitude"])
                admin = center["region"] if center and center["country_code"] == cc else region
                cities[uid] = ("city", town["name"], cc, admin or "")
                aliases[cities[uid]].update(town["alternatenames"])
            entries[cities[uid]].add(vid)

    index = defaultdict(dict)
    for entry, visits in entries.items():
        membership = frozenset(visits)
        for name in aliases[entry] | {entry[1]}:
            key = _key(name)
            if len(key) >= 2 and not key.isnumeric():
                index[key][entry] = membership
    return dict(index)


_lock = threading.Lock()


def catalog(conn, *, checkins=False):
    sql = ("SELECT id,lat,lon FROM checkins WHERE provider='foursquare' AND lat IS NOT NULL AND lon IS NOT NULL ORDER BY id"
           if checkins else "SELECT id,center_lat,center_lon FROM visits "
           "WHERE center_lat IS NOT NULL AND center_lon IS NOT NULL ORDER BY id")
    centers = tuple(tuple(r) for r in conn.execute(sql))
    with _lock:
        return _index(centers)


def resolve(conn, query: str, *, checkins=False):
    """Exact, normalized local name, optionally qualified by region or country."""
    return _resolve(catalog(conn, checkins=checkins), query, "checkin_ids" if checkins else "visit_ids")


def match_centers(centers, query: str):
    """Apply the same offline area rules to a restricted set of (key, lat, lon) tuples."""
    with _lock:
        index = _index(tuple(centers))
    hit = _resolve(index, query, "keys")
    return hit["keys"] if hit else frozenset()


def _resolve(index, query, field):
    parts = [_key(part) for part in query.split(",")]
    if not parts or not parts[0] or len(parts) > 3:
        return None
    hits = index.get(parts[0], {})
    name, _, level = parts[0].rpartition(" ")
    if not hits and level in ("region", "country", "city"):
        hits = {k: v for k, v in index.get(name, {}).items() if k[0] == level}
    for suffix in parts[1:]:
        codes = {k[2] for k in index.get(suffix, {}) if k[0] == "country"}
        hits = {k: v for k, v in hits.items() if k[2] in codes or (suffix and _key(k[3]) == suffix)}
    if not hits:
        return None
    # Prefer a city over the surrounding region of the same name. Keep
    # distinct countries and regions ambiguous until explicitly qualified.
    cities = {(k[2], _key(k[3])) for k in hits if k[0] == "city"}
    hits = {k: v for k, v in hits.items() if k[0] != "region" or (k[2], _key(k[3])) not in cities}
    if len({(k[2], _key(k[3])) for k in hits}) != 1:
        raise AmbiguousArea("Several areas match. Add a region or country after a comma.")
    key = next(iter(hits))
    return {"name": query.strip(), "kind": key[0], field: frozenset().union(*hits.values())}
