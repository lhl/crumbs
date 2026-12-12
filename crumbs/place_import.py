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


def osm_rows(path):
    """Match Overpass' node and way IDs and approximate ways by their box center."""
    import osmium
    from osmium.osm import Node, Way

    food = set(AMENITIES.split("|"))
    for obj in osmium.FileProcessor(str(path)).with_locations():
        if not isinstance(obj, (Node, Way)) or "name" not in obj.tags:
            continue
        if obj.tags.get("amenity") in food:
            sector, kind = "food", obj.tags["amenity"]
        elif obj.tags.get("tourism") in {"hotel", "hostel", "motel", "guest_house", "apartment"}:
            sector, kind = "lodging", obj.tags["tourism"]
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
        tags = dict(obj.tags)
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
                       map_values(names.common), taxonomy.hierarchy[1], to_json(sources)
                FROM read_parquet(?)
                WHERE taxonomy.hierarchy[1] IN ('food_and_drink', 'lodging')
                  AND names."primary" IS NOT NULL AND id IS NOT NULL
            """, [str(path)])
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
                yield (f"overture:{uid}", name, kind or category, None, lat, lon, alts,
                       "food" if sector == "food_and_drink" else "lodging",
                       {"category": category, "sources": json.loads(sources or "[]")})


def coverage(path):
    """Explicit complete-cell manifest. A POI alone never proves coverage."""
    with Path(path).open(newline="") as stream:
        for row in csv.DictReader(stream):
            i, j = int(row["i"]), int(row["j"])
            if not (-9000 <= i < 9000 and -18000 <= j < 18000):
                raise ValueError("invalid coverage cell")
            yield cell_key((i, j))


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
            for uid, name, kind, cuisine, lat, lon, names, sector, attribution in reader(path):
                if not name.strip() or not math.isfinite(lat) or not math.isfinite(lon) or not (
                        -90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("invalid place name or coordinates")
                stats["read"] += 1
                counts[cell_key(cell_of(lat, lon))] += 1
                fields = (name, kind, cuisine, lat, lon, json.dumps(names, ensure_ascii=False), sector)
                row = conn.execute("SELECT id,name,kind,cuisine,lat,lon,names_json,sector FROM places "
                                   "WHERE external_id=?", (uid,)).fetchone()
                if row is None:
                    pid = conn.execute(
                        "INSERT INTO places(external_id,source,name,kind,cuisine,lat,lon,names_json,sector) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (uid, source, *fields)).lastrowid
                    stats["new"] += 1
                else:
                    pid = row[0]
                    # First import order also determines the attribution used by
                    # place_links. A replay must not restore an older snapshot.
                    if tuple(row[1:]) != fields and not (old and conn.execute(
                            "SELECT 1 FROM place_sources WHERE place_id=? AND import_id>? LIMIT 1",
                            (pid, import_id)).fetchone()):
                        conn.execute("UPDATE places SET name=?,kind=?,cuisine=?,lat=?,lon=?,names_json=?,sector=?,"
                                     "source=? WHERE id=?", (*fields, source, pid))
                        stats["updated"] += 1
                # A newer reader can recognize more features in the same bytes.
                conn.execute("INSERT INTO place_sources(place_id,import_id,attribution_json) VALUES (?,?,?) "
                             "ON CONFLICT(place_id,import_id) DO NOTHING",
                             (pid, import_id, json.dumps(attribution, ensure_ascii=False)))
        if cells:
            for cell in set(coverage(cells)):
                conn.execute("INSERT OR REPLACE INTO place_fetch_cells(cell,source,places_found) VALUES (?,?,?)",
                             (cell, source, counts[cell]))
                stats["covered_cells"] += 1
    return stats
