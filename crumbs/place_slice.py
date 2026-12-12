"""Reduce local Overture Places files to a private photo and stop selection."""
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from . import places
from .place_import import local_parquet, point_coordinates

# Include the 500 m sign search with a small margin. A check-in or an existing
# guess must not influence which grid cells are available to the benchmark.
RADIUS_M = 510
MANIFEST = "crumbs-cells.csv"


def selection(conn):
    cells = set()
    for lat, lon in conn.execute("""
            SELECT gps_lat,gps_lon FROM media_items WHERE gps_lat IS NOT NULL AND gps_lon IS NOT NULL
            UNION SELECT center_lat,center_lon FROM visits WHERE center_lat IS NOT NULL AND center_lon IS NOT NULL"""):
        cells.update(places.cells_around(lat, lon, RADIUS_M))
    if not cells:
        raise ValueError("No geotagged photos or located stops to select around")
    return cells


def _extract(db, cells, source, target):
    # First scan geometry alone. Outward-rounded bbox midpoints can fall
    # across a grid boundary. Row numbers refer to the original file order.
    db.execute("CREATE OR REPLACE TEMP TABLE matched(file_row_number BIGINT)")
    with db.cursor() as scan:
        scan.execute("""SELECT file_row_number, geometry FROM read_parquet(
                     ?, file_row_number=true, hive_partitioning=false)""", [str(source)])
        while batch := scan.fetchmany(65536):
            keep = [row for row, point in batch if places.cell_of(*point_coordinates(point)) in cells]
            if keep:
                db.execute("INSERT INTO matched SELECT unnest(?::BIGINT[])", [keep])
    # Retain the fields used by import-places, including all source credits.
    return db.execute("""
        COPY (SELECT id, geometry, names, basic_category, taxonomy, sources
              FROM read_parquet($src, file_row_number=true, hive_partitioning=false)
              SEMI JOIN matched USING (file_row_number))
        TO $dst (FORMAT parquet, COMPRESSION zstd)
    """, {"src": str(source), "dst": str(target)}).fetchone()[0]


def _publish(path, directory):
    path.chmod(0o600)
    dest = directory / path.name
    try:
        dest.hardlink_to(path)
    except FileExistsError:
        if dest.is_symlink() or not dest.is_file() or _digest(dest) != _digest(path):
            raise ValueError("Different selection or output already present. Use a new directory.") from None


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _version(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def slice_places(conn, directory, paths):
    import duckdb

    sources = [local_parquet(p) for p in paths]
    if not sources:
        raise ValueError("Pass at least one Overture Places file")
    cells = selection(conn)
    out = Path(directory).expanduser()
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = out.stat()
    if out.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Choose a new output directory or a private directory you own")
    if not (out / MANIFEST).exists() and any(out.iterdir()):
        raise ValueError("Choose an empty output directory or an existing Crumbs selection")
    rows = 0
    seen = set()
    with TemporaryDirectory(dir=out, prefix=".crumbs-slice-") as tmp:
        staging = Path(tmp)
        manifest = staging / MANIFEST
        manifest.write_text("i,j\n" + "".join(f"{i},{j}\n" for i, j in sorted(cells)), encoding="ascii")
        if (out / MANIFEST).exists():
            _publish(manifest, out)
        with duckdb.connect(config={"threads": 1, "memory_limit": "768MB", "temp_directory": tmp,
                                    "autoinstall_known_extensions": False, "autoload_known_extensions": False}) as db:
            db.execute("LOAD parquet; SET enable_geoparquet_conversion=false")
            for source in sources:
                before = _version(source)
                target = staging / f"part-{_digest(source)}.parquet"
                if target in seen:
                    continue
                rows += _extract(db, cells, source, target)
                if before != _version(source):
                    raise ValueError("An input changed during processing. Retry with a stable copy.")
                seen.add(target)
        _publish(manifest, out)
        for target in sorted(seen):
            _publish(target, out)
    return {"files": len(seen), "cells": len(cells), "points": rows, "radius_m": RADIUS_M}
