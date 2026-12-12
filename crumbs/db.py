"""SQLite evidence store.

Design rules from PLAN.md section 6 / AGENTS.md: source data is never
overwritten by derived data; every derived row names its model/algorithm and
is versioned (a re-run inserts new rows, it does not update in place);
provenance is explicit (`observed` for source facts, `inferred` for model or
algorithm output, `lookup`/`confirmed` reserved for later stages).

`SCHEMA` below is the baseline (schema version 1); every later change is a
numbered step in `migrations.py`, applied by `init_schema`. Read a table's
current shape as baseline + migrations.
"""

import os
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_imports (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,             -- photos | wanderings | device (more with FEAT-SCH-02)
    scope TEXT NOT NULL,            -- human description of what was imported
    source_ref TEXT NOT NULL,       -- root path/dir the import scanned
    imported_at TEXT NOT NULL DEFAULT (datetime('now')),
    provenance TEXT NOT NULL DEFAULT 'observed'
);
CREATE TABLE IF NOT EXISTS media_items (
    id INTEGER PRIMARY KEY,
    content_hash TEXT NOT NULL UNIQUE,   -- sha256 of file bytes
    source_path TEXT NOT NULL,           -- where the original lives (read-only)
    rel_path TEXT NOT NULL,
    captured_at TEXT,                    -- raw EXIF string as imported (legacy; may carry an offset or be '')
    captured_at_source TEXT,             -- exif | filename | path-date | none (see migrations m3)
    gps_lat REAL, gps_lon REAL,
    camera_model TEXT,
    width INTEGER, height INTEGER,
    import_id INTEGER NOT NULL REFERENCES source_imports(id),
    provenance TEXT NOT NULL DEFAULT 'observed'
);
CREATE TABLE IF NOT EXISTS extractions (
    id INTEGER PRIMARY KEY,
    media_id INTEGER NOT NULL REFERENCES media_items(id),
    model TEXT NOT NULL,
    checkpoint TEXT NOT NULL,
    data_json TEXT NOT NULL,             -- parsed extraction (visible_text, dishes, place names)
    raw_text TEXT,                       -- model's full reply for audit
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    provenance TEXT NOT NULL DEFAULT 'inferred'
);
CREATE TABLE IF NOT EXISTS visit_resolutions (
    id INTEGER PRIMARY KEY,
    visit_id INTEGER NOT NULL REFERENCES visits(id),
    top_place_id INTEGER REFERENCES places(id),
    status TEXT NOT NULL,                -- candidate-strong | candidate-weak | unknown
    tier TEXT NOT NULL,                  -- strong | medium | weak
    reasons_json TEXT NOT NULL,          -- scored evidence list; the audit trail
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (visit_id, created_by)
);
CREATE TABLE IF NOT EXISTS review_questions (
    id INTEGER PRIMARY KEY,
    visit_id INTEGER NOT NULL REFERENCES visits(id),
    question TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', -- open | answered | skipped
    answer TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (visit_id, created_by)
);
CREATE TABLE IF NOT EXISTS labels (
    id INTEGER PRIMARY KEY,
    media_id INTEGER NOT NULL REFERENCES media_items(id),
    field TEXT NOT NULL,                 -- category | evidence | dish | place | visit_grouping
    value TEXT NOT NULL,                 -- the label as given (JSON for structured values)
    source TEXT NOT NULL DEFAULT 'user', -- who/what produced this label
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS classifications (
    id INTEGER PRIMARY KEY,
    media_id INTEGER NOT NULL REFERENCES media_items(id),
    model TEXT NOT NULL,
    checkpoint TEXT NOT NULL,            -- quant/config string, e.g. gguf-q4_k_m
    labels_json TEXT NOT NULL,           -- {category, evidence_types, ...}
    raw_json TEXT,                       -- full model response for audit
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    provenance TEXT NOT NULL DEFAULT 'inferred'
);
CREATE TABLE IF NOT EXISTS embeddings (
    media_id INTEGER NOT NULL REFERENCES media_items(id),
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,                -- little-endian float32
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (media_id, model)
);
CREATE TABLE IF NOT EXISTS visits (
    id INTEGER PRIMARY KEY,
    started_at TEXT, ended_at TEXT,
    center_lat REAL, center_lon REAL,
    photo_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'inferred',  -- inferred | confirmed | rejected
    created_by TEXT NOT NULL,            -- algorithm + params, e.g. group-v1(gap=6h)
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    provenance TEXT NOT NULL DEFAULT 'inferred'
);
CREATE TABLE IF NOT EXISTS visit_media (
    visit_id INTEGER NOT NULL REFERENCES visits(id),
    media_id INTEGER NOT NULL REFERENCES media_items(id),
    PRIMARY KEY (visit_id, media_id)
);
CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY,
    name TEXT,
    started_at TEXT, ended_at TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    provenance TEXT NOT NULL DEFAULT 'inferred'
);
CREATE TABLE IF NOT EXISTS trip_visits (
    trip_id INTEGER NOT NULL REFERENCES trips(id),
    visit_id INTEGER NOT NULL REFERENCES visits(id),
    PRIMARY KEY (trip_id, visit_id)
);
CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY,
    external_id TEXT NOT NULL UNIQUE,   -- e.g. osm:node/123456
    name TEXT NOT NULL,
    kind TEXT,                           -- amenity value: restaurant|cafe|bar|...
    cuisine TEXT,
    lat REAL NOT NULL, lon REAL NOT NULL,
    source TEXT NOT NULL,                -- osm-overpass | pmtiles-poi | checkin | user
    provenance TEXT NOT NULL DEFAULT 'lookup',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS visit_place_candidates (
    id INTEGER PRIMARY KEY,
    visit_id INTEGER NOT NULL REFERENCES visits(id),
    place_id INTEGER NOT NULL REFERENCES places(id),
    distance_m REAL NOT NULL,
    evidence TEXT NOT NULL,              -- gps | signage-text | checkin | user
    score REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'candidate',  -- candidate | confirmed | rejected
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (visit_id, place_id, created_by)
);
CREATE TABLE IF NOT EXISTS location_records (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,                -- wanderings | owner-device
    recorded_at TEXT NOT NULL,           -- UTC ISO
    ts_ms INTEGER NOT NULL,
    lat REAL NOT NULL, lon REAL NOT NULL,
    accuracy_m REAL,
    import_id INTEGER NOT NULL REFERENCES source_imports(id),
    provenance TEXT NOT NULL DEFAULT 'observed'
);
CREATE TABLE IF NOT EXISTS stays (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL, ended_at TEXT NOT NULL,   -- UTC ISO
    center_lat REAL NOT NULL, center_lon REAL NOT NULL,
    point_count INTEGER NOT NULL,
    created_by TEXT NOT NULL,
    provenance TEXT NOT NULL DEFAULT 'inferred',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS visit_stays (
    visit_id INTEGER NOT NULL REFERENCES visits(id),
    stay_id INTEGER NOT NULL REFERENCES stays(id),
    center_distance_m REAL NOT NULL,
    time_relation TEXT NOT NULL,         -- overlap | near (within 2h)
    PRIMARY KEY (visit_id, stay_id)
);
CREATE TABLE IF NOT EXISTS tz_estimates (   -- baseline layout; migrations m4 rebuilds it keyed by (media_id, created_by)
    media_id INTEGER PRIMARY KEY REFERENCES media_items(id),
    offset_hours INTEGER NOT NULL,       -- camera clock offset ahead of UTC that best fits the track
    track_distance_m REAL NOT NULL,      -- distance to interpolated track position at that offset
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_loc_dedupe ON location_records(ts_ms, lat, lon);
CREATE INDEX IF NOT EXISTS idx_loc_ts ON location_records(ts_ms);
CREATE INDEX IF NOT EXISTS idx_places_name ON places(name);
CREATE INDEX IF NOT EXISTS idx_media_captured ON media_items(captured_at);
CREATE INDEX IF NOT EXISTS idx_class_media ON classifications(media_id);
CREATE INDEX IF NOT EXISTS idx_class_media_model ON classifications(media_id, model, id);
CREATE INDEX IF NOT EXISTS idx_extract_media_model ON extractions(media_id, model, id);
CREATE INDEX IF NOT EXISTS idx_visit_media_media ON visit_media(media_id);
CREATE INDEX IF NOT EXISTS idx_places_lat_lon ON places(lat, lon);
-- Area-keyed place lookup cache (places.py): one row per ~1 km grid cell
-- whose places were fetched from a source, so a cell is never queried twice.
CREATE TABLE IF NOT EXISTS place_fetch_cells (
    cell TEXT NOT NULL,                  -- '<floor(lat/0.01)>:<floor(lon/0.01)>'
    source TEXT NOT NULL,                -- osm-overpass | (later) osm-extract | overture
    places_found INTEGER NOT NULL,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (cell, source)
);
-- User answers keyed to the photos they were about, not to visit ids:
-- visits are regenerated by every `group` run, so corrections are
-- re-projected onto whichever new visit holds those photos (group.py).
-- This table is the durable record; `visit_resolutions` rows with
-- created_by='user' are its projection onto the current visits.
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY,
    target TEXT NOT NULL DEFAULT 'visit_place',  -- what was corrected
    media_ids_json TEXT NOT NULL,        -- the photos the answer was about
    status TEXT NOT NULL,                -- confirmed | rejected | named | skipped | reopened | requested
    place_id INTEGER REFERENCES places(id),
    answer_json TEXT NOT NULL,           -- the answer as given
    question TEXT,                       -- the question shown, if any
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    # SQLite inherits the process umask. Reserve new evidence files privately
    # without changing the caller's umask or permissions on existing stores.
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='classifications'").fetchone():
        select_models(conn)
    return conn


def select_models(conn):
    """Install connection-local views, including on API worker connections."""
    from . import model_endpoints

    role_aware = any(row[1] == "role" for row in conn.execute("PRAGMA table_info(classifications)"))
    conn.executescript(_current_views(*model_endpoints.production_models(), role_aware=role_aware))


class ThreadLocalConnection:
    """One SQLite connection per thread, behind the sqlite3.Connection API.

    The API server handles requests on worker threads; sqlite3 connections
    must not be shared across threads, so each thread lazily opens its own
    (WAL mode lets readers proceed while another thread writes).
    """

    def __init__(self, db_path: Path):
        self._path = db_path
        self._local = threading.local()

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = connect(self._path)
        return c

    def __getattr__(self, name):
        return getattr(self._conn(), name)

    def __enter__(self):
        return self._conn().__enter__()

    def __exit__(self, *exc):
        return self._conn().__exit__(*exc)


def _current_views(decision_model: str, vision_model: str, *, role_aware=True) -> str:
    """Views over the active decision and vision models' latest rows per photo.

    Several models write `classifications` / `extractions` (production
    Glimmer runs plus PE-Core, Glimmer-DE, and sample comparators). Product
    reads go through these views so a comparator run never changes what the
    app shows (AUDIT BUG-03/04). Rebuilt on every init so CRUMBS_PRODUCTION_MODEL
    takes effect.
    """
    decision = decision_model.replace("'", "''")
    vision = vision_model.replace("'", "''")
    production = "AND role='production'" if role_aware else ""
    return f"""
DROP VIEW IF EXISTS temp.current_classification;
CREATE TEMP VIEW current_classification AS
SELECT c.*, CASE WHEN json_valid(c.raw_json)
    THEN json_type(c.raw_json,'$.recovered') IS 'true' ELSE 0 END AS recovered_prefix
FROM classifications c
WHERE c.model = '{decision}' {production} AND c.id = (
    SELECT MAX(c2.id) FROM classifications c2 WHERE c2.media_id = c.media_id AND c2.model = '{decision}' {production});
DROP VIEW IF EXISTS temp.current_extraction;
CREATE TEMP VIEW current_extraction AS
SELECT e.* FROM extractions e
WHERE e.model = '{vision}' {production} AND e.id = (
    SELECT MAX(e2.id) FROM extractions e2 WHERE e2.media_id = e.media_id AND e2.model = '{vision}' {production});
"""


def _time_view(tz_algo: str) -> str:
    """Each timed photo's wall-clock time, UTC offset, and UTC instant.

    The offset the camera recorded wins, then an owner correction, then
    the production estimate (tz.py). `tz_source` says which, so an inferred offset is never
    mistaken for an observed one. `utc` is NULL when no offset is known or
    the time is only a day (folder date).
    """
    t = tz_algo.replace("'", "''")
    off = "COALESCE(m.captured_offset_min, u.offset_min, t.offset_min)"
    return f"""
DROP VIEW IF EXISTS current_media_time;
CREATE VIEW current_media_time AS
SELECT m.id AS media_id, m.captured_local AS local, m.captured_precision AS precision,
       m.captured_at_source AS time_source, {off} AS offset_min,
       CASE WHEN m.captured_offset_min IS NOT NULL THEN 'exif-offset'
            WHEN u.offset_min IS NOT NULL THEN 'owner' ELSE t.method END AS tz_source,
       CASE WHEN u.offset_min IS NULL THEN t.zone END AS zone,
       CASE WHEN m.captured_precision = 'second' AND {off} IS NOT NULL
            THEN datetime(m.captured_local, printf('%+d minutes', -{off})) END AS utc
FROM media_items m
LEFT JOIN tz_estimates t ON t.media_id = m.id AND t.created_by = '{t}'
LEFT JOIN current_clock_edits u ON u.media_id=m.id AND u.captured_local=m.captured_local
    AND m.captured_precision='second' AND m.captured_offset_min IS NULL
WHERE m.captured_local IS NOT NULL;
"""


def init_schema(conn: sqlite3.Connection) -> None:
    from . import migrations, tz

    conn.executescript(SCHEMA)
    migrations.migrate(conn)
    select_models(conn)
    conn.executescript("BEGIN;\n" + _time_view(tz.ALGO) + "COMMIT;")
    conn.commit()
