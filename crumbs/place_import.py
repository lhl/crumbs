"""Read regional OSM and Overture files offline. No downloads or user coordinates in requests."""

import csv
import hashlib
import json
import math
import struct
from collections import Counter
from pathlib import Path

from .names import alternate_names
from .places import AMENITIES, cell_key, cell_of

# Limit the broader taxonomy branches to destinations. For example,
# travel_and_transportation also includes repair shops and travel agencies.
OVERTURE_TRANSPORT = ["airport", "airport_terminal", "bus_station", "train_station",
                      "metro_station", "light_rail_and_subway_station", "ferry_terminal"]
OVERTURE_ATTRACTIONS = [
    "historic_site", "monument", "castle", "palace", "lighthouse", "park", "national_park",
    "botanical_garden", "art_gallery", "museum", "art_museum", "history_museum", "science_museum",
    "amusement_park", "aquarium", "zoo", "sculpture_statue", "cultural_center", "stadium_arena",
]
OVERTURE_SHOPS = [
    "shopping_mall", "department_store", "bookstore", "flowers_and_gifts_store", "clothing_store",
    "womens_clothing_store", "mens_clothing_store", "shoe_store", "sporting_goods_store",
    "electronics_store", "convenience_store", "grocery_store", "supermarket", "farmers_market",
    "arts_crafts_and_hobby_store", "toy_store", "music_store", "souvenir_store", "gift_shop",
]
OSM_CATEGORIES = (
    ("food", "amenity", set(AMENITIES.split("|"))),
    ("lodging", "tourism", {"hotel", "hostel", "motel", "guest_house", "apartment"}),
    ("transport", "amenity", {"bus_station", "ferry_terminal"}),
    ("transport", "aeroway", {"aerodrome", "terminal"}),
    ("transport", "railway", {"station", "halt"}),
    ("transport", "public_transport", {"station"}),
    ("attraction", "tourism", {"attraction", "museum", "gallery", "viewpoint", "zoo", "aquarium", "theme_park"}),
    ("attraction", "historic", {"castle", "monument", "ruins", "archaeological_site"}),
    ("attraction", "leisure", {"park", "stadium", "garden"}),
    ("shop", "shop", {"mall", "department_store", "books", "gift", "clothes", "shoes", "sports",
                      "electronics", "convenience", "supermarket", "toys", "music", "craft", "souvenir"}),
)


def osm_rows(path):
    """Match Overpass' node and way IDs and approximate ways by their box center."""
    import osmium
    from osmium.osm import Node, Way

    for obj in osmium.FileProcessor(str(path)).with_locations():
        if not isinstance(obj, (Node, Way)) or "name" not in obj.tags:
            continue
        tags = dict(obj.tags)
        for sector, key, allowed in OSM_CATEGORIES:
            if tags.get(key) in allowed:
                kind = tags[key]
                break
        else:
            continue
        if isinstance(obj, Node):
            if not obj.location.valid():
                continue
            lat, lon, feature = obj.location.lat, obj.location.lon, "node"
        else:
            if not obj.nodes or any(not n.location.valid() for n in obj.nodes):
                continue
            lats, lons = zip(*((n.lat, n.lon) for n in obj.nodes))
            lat, lon = (min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2
            feature = "way"
        yield (f"osm:{feature}/{obj.id}", tags["name"], kind, tags.get("cuisine"), lat, lon,
               alternate_names(tags), sector, {"dataset": "OpenStreetMap contributors", "license": "ODbL-1.0"})


def overture_rows(path):
    """Stream point features from a local Places GeoParquet shard."""
    import duckdb

    with duckdb.connect(config={"threads": 2, "memory_limit": "768MB",
                                "enable_geoparquet_conversion": False, "autoinstall_known_extensions": False}) as db:
        try:
            result = db.execute("""
                SELECT id, names."primary", basic_category, taxonomy."primary", geometry,
                       map_values(names.common),
                       CASE WHEN taxonomy.hierarchy[1]='food_and_drink' THEN 'food'
                            WHEN taxonomy.hierarchy[1]='lodging' THEN 'lodging'
                            WHEN taxonomy."primary" IN ? THEN 'transport'
                            WHEN taxonomy."primary" IN ? THEN 'attraction'
                            WHEN taxonomy."primary" IN ? THEN 'shop' END AS crumbs_sector,
                       to_json(sources)
                FROM read_parquet(?)
                WHERE names."primary" IS NOT NULL AND id IS NOT NULL AND crumbs_sector IS NOT NULL
            """, [OVERTURE_TRANSPORT, OVERTURE_ATTRACTIONS, OVERTURE_SHOPS, str(path)])
        except duckdb.Error as e:
            raise ValueError("Expected Overture Places Parquet with basic_category and taxonomy") from e
        while rows := result.fetchmany(2048):
            for uid, name, kind, category, point, names, sector, sources in rows:
                # OGC WKB Point, EPSG:4326 longitude then latitude. Bounding
                # boxes are rounded outwards and cannot substitute for geometry.
                if not point or len(point) != 21 or point[0] not in (0, 1):
                    raise ValueError("expected a 2D WKB point")
                feature, lon, lat = struct.unpack_from("<Idd" if point[0] else ">Idd", point, 1)
                if feature != 1:
                    raise ValueError("expected WKB geometry type Point")
                alts = sorted({n for n in names or [] if n and n != name})
                yield (f"overture:{uid}", name, kind or category, None, lat, lon, alts, sector,
                       {"category": category, "sources": json.loads(sources or "[]")})


def coverage(path):
    """Explicit complete-cell manifest. A POI alone never proves coverage."""
    with Path(path).open(newline="") as stream:
        for row in csv.DictReader(stream):
            i, j = int(row["i"]), int(row["j"])
            if not (-9000 <= i < 9000 and -18000 <= j < 18000):
                raise ValueError("invalid coverage cell")
            yield cell_key((i, j))


def _remember(conn, place_id, batch_id, fields):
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


def import_places(conn, paths, cells=None):
    paths = [Path(p).expanduser().resolve(strict=True) for p in paths]
    if not paths or any(not p.is_file() or p.suffix not in {".osm", ".pbf", ".parquet"} for p in paths):
        raise ValueError("Pass local .osm, .osm.pbf or .parquet files")
    formats = {"overture" if p.suffix == ".parquet" else "osm-extract" for p in paths}
    if len(formats) != 1:
        raise ValueError("Import one provider at a time")
    source = formats.pop()
    reader = overture_rows if source == "overture" else osm_rows
    counts = Counter()
    batches = set()
    stats = {"files": len(paths), "read": 0, "new": 0, "updated": 0, "covered_cells": 0}
    with conn:
        for path in paths:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            ref = f"sha256:{digest}"
            old = conn.execute("SELECT id FROM source_imports WHERE kind=? AND source_ref=?", (source, ref)).fetchone()
            import_id = old[0] if old else conn.execute(
                "INSERT INTO source_imports(kind,scope,source_ref,provenance) VALUES (?,?,?,'lookup')",
                (source, path.name, ref)).lastrowid
            batches.add(import_id)
            for uid, name, kind, cuisine, lat, lon, names, sector, attribution in reader(path):
                if not name.strip() or not math.isfinite(lat) or not math.isfinite(lon) or not (
                        -90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("invalid place name or coordinates")
                stats["read"] += 1
                counts[cell_key(cell_of(lat, lon))] += 1
                fields = (name, kind, cuisine, lat, lon, json.dumps(names, ensure_ascii=False), sector)
                row = conn.execute("SELECT id,name,kind,cuisine,lat,lon,names_json,sector,source FROM places "
                                   "WHERE external_id=?", (uid,)).fetchone()
                if row is None:
                    pid = conn.execute(
                        "INSERT INTO places(external_id,source,name,kind,cuisine,lat,lon,names_json,sector) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (uid, source, *fields)).lastrowid
                    stats["new"] += 1
                else:
                    pid = row[0]
                    newest = conn.execute("SELECT coalesce(max(import_id),0) FROM place_sources WHERE place_id=?",
                                          (pid,)).fetchone()[0]
                    if newest > import_id:
                        # Replaying an earlier file can recover its displaced fields.
                        _remember(conn, pid, import_id, (*fields, source))
                    elif newest < import_id:
                        _remember(conn, pid, newest, tuple(row[1:]))
                    if newest <= import_id and tuple(row[1:]) != (*fields, source):
                        conn.execute("UPDATE places SET name=?,kind=?,cuisine=?,lat=?,lon=?,names_json=?,sector=?,"
                                     "source=? WHERE id=?", (*fields, source, pid))
                        stats["updated"] += 1
                # A newer reader can recognize more features in the same bytes.
                conn.execute("INSERT INTO place_sources(place_id,import_id,attribution_json) VALUES (?,?,?) "
                             "ON CONFLICT(place_id,import_id) DO NOTHING",
                             (pid, import_id, json.dumps(attribution, ensure_ascii=False)))
        if cells:
            credits = json.dumps(sorted(batches))
            for cell in set(coverage(cells)):
                conn.execute("""INSERT INTO place_fetch_cells(cell,source,places_found,batches_json) VALUES (?,?,?,?)
                    ON CONFLICT(cell,source) DO UPDATE SET places_found=excluded.places_found,
                        fetched_at=excluded.fetched_at,batches_json=excluded.batches_json
                    WHERE places_found!=excluded.places_found OR batches_json IS NOT excluded.batches_json""",
                    (cell, source, counts[cell], credits))
                stats["covered_cells"] += 1
    return stats
