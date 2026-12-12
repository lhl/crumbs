"""Versioned schema and data migrations (AUDIT REF-01).

`db.SCHEMA` is the baseline (version 1): the tables as they stood at the
hackathon submission, created with IF NOT EXISTS so an existing store is
untouched. Every later change is a numbered step here, applied once, in
order, inside a transaction, and recorded in `schema_migrations`. A fresh
store and an old one therefore go through the same steps and end up with
the same schema.

Rules for a step:
- Never rewrite source (observed) values. Steps may add columns, derive new
  columns from existing values, and rebuild derived tables.
- Steps run against the store alone: anything that needs the original
  files (e.g. re-reading EXIF) is a separate command (`crumbs backfill-time`).
- Steps must be safe on an empty store (fresh install, tests).
"""

import re
import sqlite3

from .timeutil import camera_local


def _columns(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _add_column(conn, table: str, column: str, decl: str) -> None:
    if column not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _script(conn, sql: str) -> None:
    """Run several statements inside the caller's transaction
    (`executescript` would commit first). Statements must not contain ';'."""
    for stmt in sql.split(";"):
        if stmt.strip():
            conn.execute(stmt)


def m2_runs(conn):
    _script(conn, """
    CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY,
        stage TEXT NOT NULL,                 -- group | tz | stays | correlate | candidates | reconcile | ...
        created_by TEXT NOT NULL,            -- algorithm version the run wrote
        params_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'running',  -- running | ok | failed
        stats_json TEXT,
        error TEXT,
        started_at TEXT NOT NULL DEFAULT (datetime('now')),
        finished_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_runs_stage ON runs(stage, id);
    """)


_OFFSET = re.compile(r"([+-])([0-9]{2}):?([0-9]{2})")


def parse_offset_min(text) -> int | None:
    """'+09:00' / '-0530' / 'Z' -> minutes ahead of UTC; None if absent or malformed."""
    if not text:
        return None
    text = re.sub(r"^[.,][0-9]+", "", str(text).strip())
    if text == "Z":
        return 0
    m = _OFFSET.fullmatch(text)
    if not m or int(m.group(3)) >= 60:
        return None
    sign = 1 if m.group(1) == "+" else -1
    minutes = sign * (int(m.group(2)) * 60 + int(m.group(3)))
    return minutes if -12 * 60 <= minutes <= 14 * 60 else None


def m3_media_time(conn):
    """BUG-07/10: split the camera's wall-clock time from its UTC offset.

    `captured_at` stays as imported (raw EXIF string, sometimes with an
    offset suffix, sometimes ''). New columns:
      captured_local      naive wall-clock time as the camera recorded it
      captured_offset_min UTC offset the camera recorded (EXIF OffsetTimeOriginal
                          or an ISO suffix), NULL when it recorded none
      captured_precision  'second', or 'day' for dates read from folder names
      gps_utc             the GPS fix's own UTC timestamp (EXIF GPSDateTime)
    The offset and GPS time of already-imported photos come from re-reading
    the originals with `crumbs backfill-time`.
    """
    _add_column(conn, "media_items", "captured_local", "TEXT")
    _add_column(conn, "media_items", "captured_offset_min", "INTEGER")
    _add_column(conn, "media_items", "captured_precision", "TEXT")
    _add_column(conn, "media_items", "gps_utc", "TEXT")
    rows = conn.execute(
        "SELECT id, captured_at FROM media_items WHERE captured_at IS NOT NULL AND length(captured_at) >= 19").fetchall()
    for mid, ts in rows:
        local = camera_local(ts)
        if not local:
            continue
        conn.execute(
            "UPDATE media_items SET captured_local = ?, captured_offset_min = COALESCE(captured_offset_min, ?), "
            "captured_precision = 'second' WHERE id = ?",
            (local, parse_offset_min(ts[19:]), mid))
    conn.execute("UPDATE media_items SET captured_at_source = 'none' "
                 "WHERE captured_local IS NULL AND captured_at_source = 'exif'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_media_local ON media_items(captured_local)")


def m4_tz_versioned(conn):
    """BUG-05/08: tz estimates keyed by (photo, algorithm), in minutes, with
    the method that produced each one; read through `current_media_time`."""
    if "offset_min" in _columns(conn, "tz_estimates"):
        return
    _script(conn, """
    CREATE TABLE tz_estimates_new (
        media_id INTEGER NOT NULL REFERENCES media_items(id),
        offset_min INTEGER NOT NULL,         -- camera clock minutes ahead of UTC
        zone TEXT,                           -- IANA zone when the method used one
        method TEXT NOT NULL,                -- gps-zone | track | gps-time | propagated
        track_distance_m REAL,               -- photo GPS vs track at this offset, when checked
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (media_id, created_by)
    );
    INSERT INTO tz_estimates_new (media_id, offset_min, method, track_distance_m, created_by, created_at)
        SELECT media_id, offset_hours * 60, 'track', track_distance_m, created_by, created_at FROM tz_estimates;
    DROP TABLE tz_estimates;
    ALTER TABLE tz_estimates_new RENAME TO tz_estimates;
    """)


def m5_visit_utc(conn):
    """BUG-09: visits keep wall-clock start/end for display and gain their
    UTC window, so correlation with UTC sources needs no per-visit offset."""
    _add_column(conn, "visits", "started_utc", "TEXT")
    _add_column(conn, "visits", "ended_utc", "TEXT")
    _add_column(conn, "trips", "started_utc", "TEXT")
    _add_column(conn, "trips", "ended_utc", "TEXT")


def m6_place_names(conn):
    """BUG-13/24: alternate place names, and sign-text matches kept per photo
    so regrouping never loses them and matching can be incremental."""
    _add_column(conn, "places", "names_json", "TEXT")
    _script(conn, """
    CREATE TABLE IF NOT EXISTS photo_place_matches (
        media_id INTEGER NOT NULL REFERENCES media_items(id),
        place_id INTEGER NOT NULL REFERENCES places(id),
        extraction_id INTEGER NOT NULL REFERENCES extractions(id),
        read_name TEXT NOT NULL,             -- the name as read from the photo
        matched_name TEXT NOT NULL,          -- which of the place's names matched
        similarity REAL NOT NULL,
        distance_m REAL NOT NULL,            -- photo GPS to place
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (media_id, place_id, created_by)
    );
    CREATE TABLE IF NOT EXISTS photo_match_state (
        media_id INTEGER NOT NULL REFERENCES media_items(id),
        created_by TEXT NOT NULL,
        extraction_id INTEGER NOT NULL,      -- extraction the matches were computed from
        place_max_id INTEGER NOT NULL,       -- places with a higher id were not considered yet
        PRIMARY KEY (media_id, created_by)
    )
    """)


def m7_hierarchy(conn):
    """BUG-11/12: visits are single stops with a local day; home periods;
    trips are away-from-home runs with a name, length, and distance."""
    _add_column(conn, "visits", "local_date", "TEXT")
    _add_column(conn, "trips", "days", "INTEGER")
    _add_column(conn, "trips", "away_km", "REAL")
    _add_column(conn, "trips", "home_period_id", "INTEGER")
    _script(conn, """
    CREATE TABLE IF NOT EXISTS home_periods (
        id INTEGER PRIMARY KEY,
        started_on TEXT NOT NULL,            -- first local date (inclusive)
        ended_on TEXT NOT NULL,              -- last local date (inclusive)
        center_lat REAL NOT NULL, center_lon REAL NOT NULL,
        nights INTEGER NOT NULL,             -- nights observed there
        months_json TEXT NOT NULL,           -- months whose evidence chose this home
        created_by TEXT NOT NULL,
        provenance TEXT NOT NULL DEFAULT 'inferred',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_visits_local_date ON visits(local_date)
    """)


def m8_null_island(conn):
    """Cameras without a fix (360 cameras, some compacts) write GPS 0,0.
    That is "no position", not a place in the Gulf of Guinea: such rows get
    NULL coordinates and `gps_null_island = 1`, so the fact is kept."""
    _add_column(conn, "media_items", "gps_null_island", "INTEGER NOT NULL DEFAULT 0")
    conn.execute("UPDATE media_items SET gps_null_island = 1, gps_lat = NULL, gps_lon = NULL "
                 "WHERE gps_lat = 0 AND gps_lon = 0")


def m9_review_ranking(conn):
    """BUG-14/15: ranked review questions of several kinds, and versioned
    reconcile weight sets (hand-set, or fitted from owner answers)."""
    _add_column(conn, "review_questions", "kind", "TEXT")
    _add_column(conn, "review_questions", "priority", "REAL")
    _add_column(conn, "review_questions", "place_id", "INTEGER")
    _add_column(conn, "review_questions", "media_id", "INTEGER")
    _add_column(conn, "review_questions", "subject", "TEXT")  # the place name or sign text asked about
    _script(conn, """
    CREATE TABLE IF NOT EXISTS reconcile_weights (
        id INTEGER PRIMARY KEY,
        weights_json TEXT NOT NULL,          -- evidence weights and tier thresholds
        answers INTEGER NOT NULL,            -- owner answers the set was fitted on (0 = hand-set)
        metrics_json TEXT,                   -- fit report: per-tier precision, log loss
        active INTEGER NOT NULL DEFAULT 0,   -- the set reconcile uses (at most one)
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """)


def m10_stay_local_time(conn):
    """BUG-16: stays carry local time, their zone, and an overnight flag."""
    _add_column(conn, "stays", "started_local", "TEXT")
    _add_column(conn, "stays", "ended_local", "TEXT")
    _add_column(conn, "stays", "zone", "TEXT")
    _add_column(conn, "stays", "overnight", "INTEGER NOT NULL DEFAULT 0")


def m11_review_identity(conn):
    """Never recycle a question URL after a queue rebuild or regroup."""
    _script(conn, """
    CREATE TABLE review_questions_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        visit_id INTEGER NOT NULL REFERENCES visits(id),
        question TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        answer TEXT,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        kind TEXT, priority REAL, place_id INTEGER, media_id INTEGER, subject TEXT,
        UNIQUE (visit_id, created_by)
    );
    INSERT INTO review_questions_new
        SELECT id, visit_id, question, status, answer, created_by, created_at,
               kind, priority, place_id, media_id, subject FROM review_questions;
    DROP TABLE review_questions;
    ALTER TABLE review_questions_new RENAME TO review_questions
    """)


def m12_local_views(conn):
    """Remove global model selectors. Each reader installs its own TEMP views."""
    conn.execute("DROP VIEW IF EXISTS main.current_classification")
    conn.execute("DROP VIEW IF EXISTS main.current_extraction")


def m13_place_index(conn):
    """Index point bounds, retaining exact coordinates on the original rows."""
    _script(conn, """
    ALTER TABLE places ADD COLUMN sector TEXT NOT NULL DEFAULT 'food';
    CREATE VIRTUAL TABLE place_bounds USING rtree(id, south, north, west, east);
    INSERT INTO place_bounds SELECT id, lat, lat, lon, lon FROM places;
    CREATE TABLE place_sources (
        place_id INTEGER NOT NULL REFERENCES places(id),
        import_id INTEGER NOT NULL REFERENCES source_imports(id),
        attribution_json TEXT NOT NULL,
        PRIMARY KEY (place_id, import_id)
    )
    """)
    conn.execute("""CREATE TRIGGER place_add AFTER INSERT ON places BEGIN
        INSERT OR REPLACE INTO place_bounds VALUES (NEW.id, NEW.lat, NEW.lat, NEW.lon, NEW.lon);
    END""")
    conn.execute("""CREATE TRIGGER place_move AFTER UPDATE OF lat,lon ON places BEGIN
        UPDATE place_bounds SET south=NEW.lat,north=NEW.lat,west=NEW.lon,east=NEW.lon WHERE id=NEW.id;
    END""")
    conn.execute("""CREATE TRIGGER place_remove AFTER DELETE ON places BEGIN
        DELETE FROM place_bounds WHERE id=OLD.id;
        DELETE FROM photo_match_state;
    END""")
    conn.execute("""CREATE TRIGGER place_refresh AFTER UPDATE OF name,names_json,lat,lon ON places
        WHEN OLD.name IS NOT NEW.name OR OLD.names_json IS NOT NEW.names_json
          OR OLD.lat IS NOT NEW.lat OR OLD.lon IS NOT NEW.lon BEGIN
        DELETE FROM photo_match_state;
    END""")


def m14_checkins(conn):
    """Append changed provider observations, keeping each earlier version."""
    _script(conn, """
    CREATE TABLE checkin_observations (
        id INTEGER PRIMARY KEY,
        provider TEXT NOT NULL,
        external_id TEXT NOT NULL,
        checked_utc TEXT NOT NULL,
        offset_min INTEGER,
        venue_id TEXT, venue_name TEXT, category TEXT,
        lat REAL, lon REAL,
        import_id INTEGER NOT NULL REFERENCES source_imports(id),
        provenance TEXT NOT NULL DEFAULT 'observed'
    );
    CREATE INDEX checkin_by_source ON checkin_observations(provider, external_id, id);
    CREATE INDEX checkin_by_time ON checkin_observations(checked_utc);
    CREATE VIEW checkins AS SELECT o.* FROM checkin_observations o WHERE o.id=(
        SELECT max(i.id) FROM checkin_observations i
        WHERE i.provider=o.provider AND i.external_id=o.external_id);
    CREATE TABLE sync_state (
        provider TEXT PRIMARY KEY,
        newest_id TEXT NOT NULL,
        completed_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """)


def m15_visit_checkins(conn):
    conn.execute("""CREATE TABLE visit_checkins (
        visit_id INTEGER PRIMARY KEY REFERENCES visits(id) ON DELETE CASCADE,
        checkin_id INTEGER UNIQUE NOT NULL REFERENCES checkin_observations(id),
        place_id INTEGER REFERENCES places(id),
        distance_m REAL NOT NULL, gap_s INTEGER NOT NULL,
        created_by TEXT NOT NULL, provenance TEXT NOT NULL DEFAULT 'inferred'
    )""")
    _add_column(conn, "review_questions", "checkin_id", "INTEGER REFERENCES checkin_observations(id)")


def _track_revisions(conn, *tables):
    for table in tables:
        conn.execute("INSERT INTO revisions VALUES (?,0)", (table,))
        for event in ("INSERT", "UPDATE", "DELETE"):
            conn.execute(f"""CREATE TRIGGER revision_{table}_{event} AFTER {event} ON {table} BEGIN
                UPDATE revisions SET revision=revision+1 WHERE dataset='{table}';
            END""")


def m16_pipeline(conn):
    """Transactionally invalidate stages on input edits, including direct SQL."""
    conn.execute("CREATE TABLE revisions(dataset TEXT PRIMARY KEY, revision INTEGER NOT NULL)")
    conn.execute("CREATE TABLE pipeline_state(stage TEXT PRIMARY KEY, signature TEXT NOT NULL)")
    _track_revisions(conn, "media_items", "location_records", "tz_estimates", "visits", "visit_media",
                     "trips", "trip_visits", "home_periods", "stays", "visit_stays", "places",
                     "place_fetch_cells", "visit_place_candidates", "reconcile_weights",
                     "checkin_observations", "corrections", "visit_resolutions", "visit_checkins",
                     "review_questions", "classifications", "extractions")


def m17_place_lookup(conn):
    """Look up close visits for a named place without scanning every candidate."""
    conn.execute("CREATE INDEX places_name_nocase ON places(name COLLATE NOCASE)")
    conn.execute("CREATE INDEX candidates_by_place ON visit_place_candidates(place_id,visit_id)")


def m18_itineraries(conn):
    """Source itinerary observations kept separate from visits and actual travel."""
    _script(conn, """
    CREATE TABLE itinerary_observations (
        id INTEGER PRIMARY KEY,
        provider TEXT NOT NULL, event_key TEXT NOT NULL,
        sequence INTEGER NOT NULL, revised_utc TEXT NOT NULL,
        kind TEXT NOT NULL, status TEXT NOT NULL,
        starts_at TEXT NOT NULL, ends_at TEXT, time_kind TEXT NOT NULL,
        starts_utc TEXT, ends_utc TEXT,
        name TEXT, flight_number TEXT, origin TEXT, destination TEXT,
        lat REAL, lon REAL,
        import_id INTEGER NOT NULL REFERENCES source_imports(id),
        provenance TEXT NOT NULL DEFAULT 'observed',
        UNIQUE(provider,event_key,sequence,revised_utc)
    );
    CREATE VIEW itinerary_latest AS
        SELECT e.* FROM itinerary_observations e WHERE id=(
            SELECT id FROM itinerary_observations i WHERE i.provider=e.provider AND i.event_key=e.event_key
            ORDER BY i.sequence DESC,i.revised_utc DESC LIMIT 1);
    CREATE VIEW itinerary_events AS SELECT * FROM itinerary_latest WHERE status!='cancelled'
    """)


def m19_sync_coverage(conn):
    """Keep the last complete history scan independent of incremental refreshes."""
    for name, kind in (("full_at", "TEXT"), ("full_readable", "INTEGER"), ("full_reported", "INTEGER")):
        _add_column(conn, "sync_state", name, kind)


def m20_flights(conn):
    """Flighty exports have airport clocks and no reliable event revision time."""
    _script(conn, """
    CREATE TABLE flight_observations (
        id INTEGER PRIMARY KEY,
        event_key TEXT NOT NULL,
        version_hash TEXT NOT NULL,
        departure_day TEXT NOT NULL,
        flight_number TEXT,
        origin TEXT NOT NULL, destination TEXT NOT NULL, diverted_to TEXT,
        cancelled INTEGER,
        clocks_json TEXT NOT NULL,
        import_id INTEGER NOT NULL REFERENCES source_imports(id),
        provenance TEXT NOT NULL DEFAULT 'observed',
        UNIQUE(event_key,version_hash)
    );
    CREATE VIEW flights AS SELECT f.* FROM flight_observations f WHERE f.id=(
        SELECT max(id) FROM flight_observations i WHERE i.event_key=f.event_key)
    """)


def m21_label_collection(conn):
    """Older labels did not record how they were collected."""
    _add_column(conn, "labels", "method", "TEXT")
    conn.execute("CREATE INDEX idx_labels_photo ON labels(media_id,source,field)")


def m22_model_roles(conn):
    """Separate evaluation reads even when the model and checkpoint coincide.

    Preserve the sole Glimmer read for any photo. The early GGUF sample
    doubles as production evidence until its replacement actually exists.
    """
    for table in ("classifications", "extractions"):
        _add_column(conn, table, "role", "TEXT NOT NULL DEFAULT 'production' "
                    "CHECK(role IN ('production','comparator'))")
        conn.execute(f"""UPDATE {table} AS sample SET role='comparator'
            WHERE sample.model IN ('pe-core-l14-336', 'glimmer-de') OR
            (sample.model='muse-glimmer-30b' AND sample.checkpoint='gguf-q4_k_m+mmproj'
             AND EXISTS (SELECT 1 FROM {table} later WHERE later.media_id=sample.media_id
                         AND later.model=sample.model AND later.id>sample.id
                         AND later.checkpoint IN ('fp8-block-vllm','shisa-ai/Muse-Glimmer-30B-FP8-BLOCK')))""")
        # Evaluation-only writes must never invalidate the production queue.
        for event, condition in (("INSERT", "NEW.role='production'"), ("DELETE", "OLD.role='production'"),
                                 ("UPDATE", "OLD.role='production' OR NEW.role='production'")):
            trigger = f"revision_{table}_{event}"
            conn.execute(f"DROP TRIGGER {trigger}")
            conn.execute(f"""CREATE TRIGGER {trigger} AFTER {event} ON {table} WHEN {condition} BEGIN
                UPDATE revisions SET revision=revision+1 WHERE dataset='{table}';
                END""")


def m23_track_sources(conn):
    """An identical device report must not disappear into an imported track."""
    conn.execute("DROP INDEX idx_loc_dedupe")
    conn.execute("CREATE UNIQUE INDEX idx_loc_dedupe ON location_records(ts_ms,lat,lon,source)")


def m24_sync_latest(conn):
    """Keep the provider total from the latest completed run, including incremental syncs."""
    _add_column(conn, "sync_state", "latest_reported", "INTEGER")


def m25_place_links(conn):
    """Keep inferred venue identity separate from observations and camera-stop scores."""
    _script(conn, """
    CREATE TABLE place_links (
        provider TEXT NOT NULL, venue_id TEXT NOT NULL,
        place_id INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,
        basis TEXT NOT NULL CHECK(basis IN ('provider-id','name','compact')),
        state TEXT NOT NULL CHECK(state IN ('linked','suggested','ambiguous','conflict','unlocated')),
        distance_m REAL, names_agree INTEGER,
        run_id INTEGER NOT NULL REFERENCES runs(id),
        input_revision INTEGER NOT NULL, provenance TEXT NOT NULL DEFAULT 'inferred',
        PRIMARY KEY (provider,venue_id,place_id)
    );
    CREATE UNIQUE INDEX linked_venue ON place_links(provider,venue_id) WHERE state='linked';
    CREATE UNIQUE INDEX linked_place ON place_links(provider,place_id) WHERE state='linked';
    CREATE VIEW place_link_revision AS SELECT sum(revision) AS rev FROM revisions
        WHERE dataset IN ('places', 'place_sources', 'checkin_observations');
    CREATE VIEW current_place_links AS SELECT * FROM place_links
        WHERE input_revision=(SELECT rev FROM place_link_revision)
    """)
    _track_revisions(conn, "place_sources", "place_links")


def m26_regions(conn):
    """Keep saved prompt scans separate from verified, usable mask geometry."""
    _script(conn, """
    CREATE TABLE region_scans (
        id INTEGER PRIMARY KEY, media_id INTEGER NOT NULL REFERENCES media_items(id),
        import_id INTEGER NOT NULL REFERENCES source_imports(id),
        run_id INTEGER NOT NULL REFERENCES runs(id), model TEXT NOT NULL,
        prompts_json TEXT NOT NULL, provenance TEXT NOT NULL DEFAULT 'inferred',
        UNIQUE(media_id, import_id)
    );
    CREATE TABLE regions (
        id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES region_scans(id) ON DELETE CASCADE,
        prompt TEXT NOT NULL, score REAL NOT NULL, coverage REAL NOT NULL,
        width INTEGER NOT NULL, height INTEGER NOT NULL,
        x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, x1 INTEGER NOT NULL, y1 INTEGER NOT NULL,
        mask_hash TEXT NOT NULL, UNIQUE(scan_id, prompt),
        CHECK (0 <= x0 AND x0 < x1 AND x1 <= width AND 0 <= y0 AND y0 < y1 AND y1 <= height)
    );
    CREATE VIEW current_regions AS
        SELECT * FROM (
            SELECT s.media_id,s.model,s.run_id,s.provenance,r.*,
                   row_number() OVER (PARTITION BY s.media_id,s.model,r.prompt
                                      ORDER BY r.width*r.height DESC,r.score DESC,r.id DESC) AS preference
            FROM region_scans s JOIN regions r ON r.scan_id=s.id
        ) WHERE preference=1
    """)


def m27_checkin_history(conn):
    """A recovered earlier observation must never become the current version of a known check-in."""
    _add_column(conn, "checkin_observations", "historical", "INTEGER NOT NULL DEFAULT 0 CHECK(historical IN (0,1))")
    _script(conn, """
    DROP VIEW checkins;
    CREATE INDEX current_checkin_by_source ON checkin_observations(provider,external_id,id) WHERE historical=0;
    CREATE VIEW checkins AS SELECT o.* FROM checkin_observations o WHERE o.historical=0 AND o.id=(
        SELECT max(i.id) FROM checkin_observations i
        WHERE i.provider=o.provider AND i.external_id=o.external_id AND i.historical=0);
    DROP TRIGGER revision_checkin_observations_insert
    """)
    conn.execute("""CREATE TRIGGER revision_checkin_observations_insert AFTER INSERT ON checkin_observations
                    WHEN new.historical=0 BEGIN
                        UPDATE revisions SET revision=revision+1 WHERE dataset='checkin_observations';
                    END""")


def m28_lodging_reviews(conn):
    """Owner lodging judgments outlive rebuilds of stays and trips."""
    _script(conn, """
    CREATE TABLE lodging_reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        night_key TEXT NOT NULL, night TEXT NOT NULL,
        decision TEXT NOT NULL CHECK (decision IN ('stay','dismiss','clear')),
        name TEXT CHECK (decision='stay' OR name IS NULL),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        created_by TEXT NOT NULL DEFAULT 'user', provenance TEXT NOT NULL DEFAULT 'confirmed'
    );
    CREATE INDEX lodging_review_history ON lodging_reviews(night_key,id);
    CREATE VIEW current_lodging_reviews AS SELECT * FROM lodging_reviews r
        WHERE id=(SELECT max(h.id) FROM lodging_reviews h WHERE h.night_key=r.night_key)
    """)


def m29_trip_segments(conn):
    """Keep the trip outline separate from its mutable stop and dwell inputs."""
    _script(conn, """
    CREATE VIEW segment_revision AS SELECT sum(revision) AS rev FROM revisions
        WHERE dataset IN ('visits','trips','trip_visits','home_periods','stays');
    CREATE TABLE trip_segments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, started_utc TEXT NOT NULL, ended_utc TEXT NOT NULL,
        first_day TEXT, last_day TEXT, zone TEXT,
        area TEXT, level TEXT CHECK(level IN ('city','region')), country TEXT,
        confidence TEXT NOT NULL CHECK(confidence IN ('approximate','unknown')),
        basis TEXT NOT NULL, revision INTEGER NOT NULL,
        run_id INTEGER NOT NULL REFERENCES runs(id), created_by TEXT NOT NULL,
        provenance TEXT NOT NULL DEFAULT 'inferred',
        UNIQUE(trip_id,position)
    );
    CREATE TABLE segment_visits (
        segment_id INTEGER NOT NULL REFERENCES trip_segments(id) ON DELETE CASCADE,
        visit_id INTEGER NOT NULL REFERENCES visits(id) ON DELETE CASCADE,
        PRIMARY KEY(segment_id,visit_id)
    );
    CREATE INDEX segment_by_visit ON segment_visits(visit_id);
    CREATE TABLE segment_nights (
        segment_id INTEGER NOT NULL REFERENCES trip_segments(id) ON DELETE CASCADE,
        stay_id INTEGER NOT NULL REFERENCES stays(id) ON DELETE CASCADE,
        night_key TEXT NOT NULL, night TEXT NOT NULL,
        PRIMARY KEY(segment_id,night_key)
    );
    CREATE INDEX segment_by_stay ON segment_nights(stay_id);
    CREATE VIEW current_trip_segments AS SELECT * FROM trip_segments
        WHERE revision=(SELECT rev FROM segment_revision)
    """)
    _track_revisions(conn, "trip_segments", "segment_visits", "segment_nights")


def m30_source_events(conn, extra_sources=""):
    """Current source records, one per observation. Keep private payloads in their own tables."""
    conn.execute("""CREATE VIEW source_events(
        source,record_id,import_id,kind,day,local_time,utc,precision,time_source,zone_source,role
    ) AS
        SELECT 'photos',m.id,m.import_id,'photo',substr(t.local,1,10),
               CASE WHEN t.precision='second' THEN t.local END,t.utc,t.precision,
               m.captured_at_source,t.tz_source,'observation'
          FROM media_items m LEFT JOIN current_media_time t ON t.media_id=m.id
        UNION ALL
        SELECT source,id,import_id,'gps_point',substr(recorded_at,1,10),NULL,recorded_at,
               'instant','recorded','UTC','observation' FROM location_records
        UNION ALL
        SELECT provider,id,import_id,'checkin',
               coalesce(date(checked_utc,printf('%+d minutes',coalesce(offset_min,0))),substr(checked_utc,1,10)),
               CASE WHEN offset_min IS NOT NULL THEN datetime(checked_utc,printf('%+d minutes',offset_min)) END,
               checked_utc,'second','recorded',CASE WHEN offset_min IS NULL THEN 'UTC' ELSE 'provider-offset' END,
               'observation' FROM checkins
        UNION ALL
        SELECT provider,id,import_id,kind,substr(starts_at,1,10),
               CASE WHEN time_kind!='date' THEN starts_at END,starts_utc,
               CASE WHEN time_kind='date' THEN 'day' ELSE 'second' END,
               CASE WHEN provider='msgvault' THEN 'reservation' ELSE 'calendar' END,time_kind,'plan'
          FROM itinerary_events
        UNION ALL
        SELECT 'flighty',id,import_id,'flight',departure_day,NULL,NULL,'day','departure-day',NULL,'flight-record'
          FROM flights WHERE cancelled IS NOT 1""" + extra_sources)


def m31_original_locations(conn):
    """Additional paths found by content, with the first import left intact."""
    conn.execute("""CREATE TABLE media_locations (
        media_id INTEGER NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
        source_path TEXT NOT NULL,
        import_id INTEGER NOT NULL REFERENCES source_imports(id),
        linked_at TEXT NOT NULL DEFAULT (datetime('now')),
        provenance TEXT NOT NULL DEFAULT 'observed',
        PRIMARY KEY(media_id, source_path))""")


def m32_visit_bounds(conn):
    """Index visits with complete centers and keep the bounds in the same transaction."""
    conn.execute("CREATE VIRTUAL TABLE visit_bounds USING rtree(id,south,north,west,east)")
    conn.execute("""INSERT INTO visit_bounds SELECT id,center_lat,center_lat,center_lon,center_lon
                    FROM visits WHERE center_lat IS NOT NULL AND center_lon IS NOT NULL""")
    for event, clause, key in (("add", "INSERT", "NEW"), ("move", "UPDATE OF id,center_lat,center_lon", "OLD")):
        conn.execute(f"""CREATE TRIGGER visit_bounds_{event} AFTER {clause} ON visits BEGIN
            DELETE FROM visit_bounds WHERE id={key}.id;
            INSERT INTO visit_bounds SELECT NEW.id,NEW.center_lat,NEW.center_lat,NEW.center_lon,NEW.center_lon
                WHERE NEW.center_lat IS NOT NULL AND NEW.center_lon IS NOT NULL;
        END""")
    conn.execute("""CREATE TRIGGER visit_bounds_remove AFTER DELETE ON visits BEGIN
        DELETE FROM visit_bounds WHERE id=OLD.id;
    END""")


def m33_sector_changes(conn):
    """A place can leave or enter the fuzzy sign pool without changing coordinates."""
    conn.execute("""CREATE TRIGGER place_sector_refresh AFTER UPDATE OF sector ON places
        WHEN OLD.sector IS NOT NEW.sector BEGIN
        DELETE FROM photo_match_state;
    END""")


def m34_descriptions(conn):
    """Explicit, versioned multi-label comparisons never replace production evidence."""
    conn.execute("""CREATE TABLE photo_descriptions(
        id INTEGER PRIMARY KEY,
        media_id INTEGER NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
        model TEXT NOT NULL, checkpoint TEXT NOT NULL, created_by TEXT NOT NULL,
        data_json TEXT NOT NULL CHECK(json_valid(data_json)), run_id INTEGER NOT NULL REFERENCES runs(id),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        provenance TEXT NOT NULL DEFAULT 'inferred',
        UNIQUE(media_id,model,checkpoint,created_by)
    )""")


def m35_description_revision(conn):
    """Invalidate owner searches when a description changes."""
    _track_revisions(conn, "photo_descriptions")


def m36_moments(conn):
    """A time partition independent of classifications, extraction models and rankings."""
    _script(conn, """
    CREATE TABLE moments (
        id INTEGER PRIMARY KEY,
        visit_id INTEGER NOT NULL REFERENCES visits(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, local_date TEXT NOT NULL, offset_min INTEGER,
        started_local TEXT NOT NULL, ended_local TEXT NOT NULL, started_utc TEXT, ended_utc TEXT,
        run_id INTEGER NOT NULL REFERENCES runs(id), created_by TEXT NOT NULL,
        provenance TEXT NOT NULL DEFAULT 'inferred', UNIQUE (visit_id,position)
    );
    CREATE INDEX moment_by_day ON moments(local_date,started_utc);
    CREATE TABLE moment_media (
        moment_id INTEGER NOT NULL REFERENCES moments(id) ON DELETE CASCADE,
        media_id INTEGER NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, PRIMARY KEY(moment_id,position), UNIQUE(moment_id,media_id)
    );
    CREATE INDEX moment_by_photo ON moment_media(media_id);
    CREATE TABLE moment_snapshot (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        run_id INTEGER NOT NULL REFERENCES runs(id), revision INTEGER NOT NULL
    );
    CREATE VIEW moment_revision AS SELECT sum(revision) AS rev FROM revisions WHERE dataset IN (
         'media_items','tz_estimates','visits','visit_media','moments','moment_media');
    CREATE VIEW current_moments AS SELECT * FROM moments WHERE run_id=(
         SELECT run_id FROM moment_snapshot WHERE revision=(SELECT rev FROM moment_revision))
    """)
    _track_revisions(conn, "moments", "moment_media", "moment_snapshot")


def m37_burst_revisions(conn):
    _track_revisions(conn, "labels", "embeddings")


def m38_import_indexes(conn):
    for table in ("media_items", "media_locations", "location_records", "checkin_observations",
                  "itinerary_observations", "flight_observations", "place_sources", "region_scans"):
        conn.execute(f"CREATE INDEX {table}_by_import ON {table}(import_id)")


def m39_import_control(conn):
    """Bind removal previews to this archive and invalidate concurrent syncs."""
    _track_revisions(conn, "source_imports", "sync_state", "region_scans", "regions",
                     "itinerary_observations", "flight_observations", "media_locations")
    _script(conn, """
        CREATE TABLE import_control (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            archive_key BLOB NOT NULL, checkins INTEGER NOT NULL);
        INSERT INTO import_control VALUES(1,randomblob(32),0);
    """)
    for event, when in (("INSERT", "NEW.kind='foursquare'"), ("DELETE", "OLD.kind='foursquare'"),
                        ("UPDATE", "NEW.kind='foursquare' OR OLD.kind='foursquare'")):
        conn.execute(f"""CREATE TRIGGER checkin_batch_{event} AFTER {event} ON source_imports WHEN {when}
                         BEGIN UPDATE import_control SET checkins=checkins+1; END""")


def m40_batch_guards(conn):
    """Do not let a stale writer attach data to an erased source batch."""
    for table in ("media_items", "media_locations", "location_records", "checkin_observations",
                  "itinerary_observations", "flight_observations", "place_sources", "region_scans"):
        for event, command in (("insert", "INSERT"), ("move", "UPDATE OF import_id")):
            conn.execute(f"""CREATE TRIGGER guard_{table}_{event} BEFORE {command} ON {table}
                WHEN EXISTS(SELECT 1 FROM source_imports WHERE id=NEW.import_id AND kind='removed')
                BEGIN SELECT RAISE(ABORT,'This source import was removed'); END""")
    conn.execute("DROP TRIGGER revision_checkin_observations_delete")
    conn.execute("""CREATE TRIGGER revision_checkin_observations_delete AFTER DELETE ON checkin_observations
                    WHEN OLD.historical=0 BEGIN
                        UPDATE revisions SET revision=revision+1 WHERE dataset='checkin_observations';
                    END""")
    _track_revisions(conn, "lodging_reviews")


def m41_photo_ids(conn):
    """Reserve old media IDs without rebuilding the referenced evidence table."""
    _script(conn, """
    CREATE TABLE media_sequence (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_id INTEGER NOT NULL
    );
    INSERT INTO media_sequence SELECT 1,coalesce(max(id),0) FROM media_items
    """)
    conn.execute("""CREATE TRIGGER advance_media_sequence AFTER INSERT ON media_items
                    BEGIN UPDATE media_sequence SET last_id=max(last_id,NEW.id); END""")


def m42_directory_versions(conn):
    """Remember displaced listing fields and which files vouch for each complete cell."""
    _add_column(conn, "place_fetch_cells", "batches_json",
                "TEXT CHECK(batches_json IS NULL OR json_valid(batches_json))")
    # Attribution changes invalidate removal previews, but do not alter the
    # area available for candidate search.
    conn.execute("DROP TRIGGER revision_place_fetch_cells_update")
    conn.execute("""CREATE TRIGGER revision_place_fetch_cells_update AFTER UPDATE ON place_fetch_cells
                    WHEN OLD.cell IS NOT NEW.cell OR OLD.source IS NOT NEW.source
                         OR OLD.places_found IS NOT NEW.places_found BEGIN
                        UPDATE revisions SET revision=revision+1 WHERE dataset='place_fetch_cells';
                    END""")
    conn.execute("INSERT INTO revisions VALUES ('coverage_attribution',0)")
    conn.execute("""CREATE TRIGGER coverage_credit AFTER UPDATE OF batches_json ON place_fetch_cells
                    WHEN OLD.batches_json IS NOT NEW.batches_json BEGIN
                        UPDATE revisions SET revision=revision+1 WHERE dataset='coverage_attribution';
                    END""")
    _script(conn, """
        CREATE TABLE place_snapshots (
            place_id INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,
            batch_id INTEGER NOT NULL CHECK(batch_id>=0),
            name TEXT NOT NULL, kind TEXT, cuisine TEXT, lat REAL NOT NULL, lon REAL NOT NULL,
            names_json TEXT, sector TEXT NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY(place_id,batch_id)
        )
    """)
    conn.execute("""CREATE TRIGGER clear_snapshot AFTER DELETE ON place_sources BEGIN
                    DELETE FROM place_snapshots WHERE place_id=OLD.place_id AND batch_id=OLD.import_id;
                    END""")
    _track_revisions(conn, "place_snapshots")


def m43_place_ids(conn):
    """Prevent old place references from pointing to another business after removal."""
    _script(conn, """
        CREATE TABLE place_sequence (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_id INTEGER NOT NULL
        );
        INSERT INTO place_sequence SELECT 1,coalesce(max(id),0) FROM places
    """)
    conn.execute("""CREATE TRIGGER advance_place_sequence AFTER INSERT ON places
                    BEGIN UPDATE place_sequence SET last_id=max(last_id,NEW.id); END""")
    # Without these each deleted listing can scan every dependent row.
    for table in ("photo_place_matches", "visit_checkins", "review_questions", "corrections", "place_links"):
        conn.execute(f"CREATE INDEX {table}_by_place ON {table}(place_id)")
    conn.execute("CREATE INDEX resolutions_by_place ON visit_resolutions(top_place_id)")


def m44_trip_names(conn):
    """Owner names follow a distinct set of photos, independent of regenerated trip IDs."""
    _script(conn, """
        CREATE TABLE trip_names (
            id INTEGER PRIMARY KEY AUTOINCREMENT, trip_key TEXT NOT NULL,
            media_ids_json TEXT NOT NULL CHECK(json_valid(media_ids_json)),
            name TEXT CHECK(name IS NULL OR length(name) BETWEEN 1 AND 160),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            provenance TEXT NOT NULL DEFAULT 'user'
        );
        CREATE INDEX names_by_trip ON trip_names(trip_key,id);
        CREATE VIEW latest_trip_names AS SELECT * FROM trip_names
            WHERE id IN (SELECT max(id) FROM trip_names GROUP BY trip_key)
    """)
    _track_revisions(conn, "trip_names")


def m45_home_reviews(conn):
    """Retain the private baseline when a suggestion is excluded from trip inference."""
    _script(conn, """
        CREATE TABLE home_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT, period_key TEXT NOT NULL,
            decision TEXT NOT NULL CHECK(decision IN ('confirm','exclude','clear')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            provenance TEXT NOT NULL DEFAULT 'user'
        );
        CREATE INDEX reviews_by_period ON home_reviews(period_key,id);
        CREATE VIEW current_home_reviews AS SELECT * FROM home_reviews
            WHERE id IN (SELECT max(id) FROM home_reviews GROUP BY period_key);
        INSERT INTO revisions VALUES ('home_exclusions',0)
    """)
    _track_revisions(conn, "home_reviews")
    # Confirmation alone does not change the effective baseline. The normal
    # writer only appends. Invalidate conservatively after direct edits.
    for event in ("INSERT", "UPDATE", "DELETE"):
        when = "" if event != "INSERT" else """WHEN NEW.decision='exclude' OR
            (SELECT decision FROM home_reviews WHERE period_key=NEW.period_key AND id<NEW.id
             ORDER BY id DESC LIMIT 1)='exclude'"""
        conn.execute(f"""CREATE TRIGGER home_baseline_{event} AFTER {event} ON home_reviews {when} BEGIN
            UPDATE revisions SET revision=revision+1 WHERE dataset='home_exclusions';
        END""")


def m46_photo_documents(conn):
    """Keep selected document fields out of the regular extraction and search views."""
    conn.execute("""CREATE TABLE photo_documents(
        id INTEGER PRIMARY KEY,
        media_id INTEGER NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
        model TEXT NOT NULL, checkpoint TEXT NOT NULL, created_by TEXT NOT NULL,
        data_json TEXT NOT NULL CHECK(json_valid(data_json)), run_id INTEGER NOT NULL REFERENCES runs(id),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        provenance TEXT NOT NULL DEFAULT 'inferred',
        UNIQUE(media_id,model,checkpoint,created_by)
    )""")
    _track_revisions(conn, "photo_documents")


def m47_trip_boundaries(conn):
    """Rebuild the inferred sequence and retain owner decisions independently."""
    _add_column(conn, "trips", "boundary_source", "TEXT NOT NULL DEFAULT 'inferred'")
    _script(conn, """
    CREATE TABLE trip_basis (
        visit_id INTEGER PRIMARY KEY REFERENCES visits(id) ON DELETE CASCADE,
        position INTEGER UNIQUE NOT NULL, group_key TEXT NOT NULL, boundary_key TEXT UNIQUE
    );
    CREATE TABLE trip_edits (
        id INTEGER PRIMARY KEY, boundary_key TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('split','join','clear')),
        before_day TEXT NOT NULL, after_day TEXT NOT NULL,
        media_ids_json TEXT NOT NULL CHECK(json_valid(media_ids_json)),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        provenance TEXT NOT NULL DEFAULT 'user'
    );
    CREATE INDEX trip_edit_history ON trip_edits(boundary_key,id);
    CREATE VIEW current_trip_edits AS SELECT e.* FROM trip_edits e WHERE id=(
        SELECT max(id) FROM trip_edits i WHERE i.boundary_key=e.boundary_key)
    """)
    _track_revisions(conn, "trip_basis", "trip_edits")


def m48_video_frames(conn):
    """One source event per clip, regardless of the number of sampled frames."""
    _script(conn, """
    CREATE TABLE videos (
        id INTEGER PRIMARY KEY AUTOINCREMENT, content_hash TEXT NOT NULL UNIQUE,
        source_path TEXT NOT NULL, import_id INTEGER NOT NULL REFERENCES source_imports(id),
        width INTEGER NOT NULL, height INTEGER NOT NULL, duration_ms INTEGER,
        captured_local TEXT, captured_utc TEXT, offset_min INTEGER, precision TEXT,
        time_source TEXT NOT NULL, container_created TEXT,
        gps_lat REAL, gps_lon REAL, asset_key TEXT,
        provenance TEXT NOT NULL DEFAULT 'observed'
    );
    CREATE TABLE video_frames (
        video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
        at_ms INTEGER NOT NULL CHECK(at_ms>=0), jpeg BLOB NOT NULL, digest TEXT NOT NULL,
        created_by TEXT NOT NULL, PRIMARY KEY(video_id,at_ms)
    );
    DROP VIEW source_events
    """)
    _events_with_videos(conn)
    _track_revisions(conn, "videos", "video_frames")


def _events_with_videos(conn, extra_sources=""):
    m30_source_events(conn, """
        UNION ALL
        SELECT 'videos',id,import_id,'video',substr(captured_local,1,10),
               CASE WHEN precision='second' THEN captured_local END,captured_utc,precision,time_source,
               CASE WHEN offset_min IS NOT NULL THEN 'recorded-offset' END,'observation' FROM videos""" + extra_sources)


def m49_live_photos(conn):
    """Apple still and motion resources remain separate source records."""
    _script(conn, """
    CREATE TABLE photo_asset_keys (
        media_id INTEGER PRIMARY KEY REFERENCES media_items(id) ON DELETE CASCADE,
        asset_key TEXT NOT NULL
    );
    CREATE INDEX photo_by_asset ON photo_asset_keys(asset_key);
    CREATE INDEX video_by_asset ON videos(asset_key) WHERE asset_key IS NOT NULL;
    CREATE VIEW live_photo_pairs AS
        SELECT p.media_id,v.id AS video_id
        FROM photo_asset_keys p JOIN videos v ON v.asset_key=p.asset_key
        WHERE NOT EXISTS (SELECT 1 FROM photo_asset_keys s
                          WHERE s.asset_key=p.asset_key AND s.media_id!=p.media_id)
          AND NOT EXISTS (SELECT 1 FROM videos m WHERE m.asset_key=v.asset_key AND m.id!=v.id)
    """)
    _track_revisions(conn, "photo_asset_keys")


def m50_mail_references(conn):
    """Private links to structured booking messages. No raw mail in this archive."""
    _script(conn, """
    CREATE TABLE mail_references (
        plan_id INTEGER PRIMARY KEY REFERENCES itinerary_observations(id) ON DELETE CASCADE,
        vault_key TEXT NOT NULL, message_id INTEGER NOT NULL,
        rule_number INTEGER NOT NULL, rule_key TEXT NOT NULL
    );
    DROP VIEW source_events
    """)
    _events_with_videos(conn)
    _track_revisions(conn, "mail_references")


def m51_train_fields(conn):
    """Typed station names and service for owner comparisons to printed rail tickets."""
    for field in ("departure_station", "arrival_station", "train_number"):
        conn.execute(f"ALTER TABLE mail_references ADD COLUMN {field} TEXT")


def m52_google_visits(conn):
    """Provider-estimated visits have intervals, independent of GPS points and photo stops."""
    _script(conn, """
    CREATE TABLE timeline_visits (
        id INTEGER PRIMARY KEY AUTOINCREMENT, import_id INTEGER NOT NULL REFERENCES source_imports(id),
        observation_key TEXT NOT NULL UNIQUE, format TEXT NOT NULL,
        starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, starts_utc TEXT NOT NULL, ends_utc TEXT NOT NULL,
        zone_source TEXT NOT NULL, place_key TEXT, name TEXT, lat REAL, lon REAL,
        provenance TEXT NOT NULL DEFAULT 'provider-estimate',
        CHECK(ends_utc > starts_utc),
        CHECK((lat IS NULL)=(lon IS NULL) AND lat BETWEEN -90 AND 90 AND lon BETWEEN -180 AND 180)
    );
    CREATE INDEX timeline_by_batch ON timeline_visits(import_id);
    CREATE INDEX timeline_by_start ON timeline_visits(starts_utc, ends_utc);
    CREATE INDEX timeline_by_place ON timeline_visits(place_key) WHERE place_key IS NOT NULL;
    DROP VIEW source_events
    """)
    _events_with_videos(conn, """
        UNION ALL
        SELECT 'google-timeline',id,import_id,'timeline_visit',substr(starts_at,1,10),
               CASE WHEN zone_source!='UTC' THEN starts_at END,starts_utc,
               'instant','provider',zone_source,'provider-estimate' FROM timeline_visits""")
    _track_revisions(conn, "timeline_visits")


def m53_swarm_downloads(conn):
    """Keep check-in positions and precise export clocks apart from venue coordinates."""
    conn.execute("""
        CREATE TABLE swarm_details (
            observation_id INTEGER PRIMARY KEY REFERENCES checkin_observations(id) ON DELETE CASCADE,
            version_hash TEXT NOT NULL,
            precise_utc TEXT NOT NULL,
            lat REAL, lon REAL, accuracy_m REAL,
            CHECK((lat IS NULL)=(lon IS NULL) AND lat BETWEEN -90 AND 90 AND lon BETWEEN -180 AND 180),
            CHECK(accuracy_m IS NULL OR (lat IS NOT NULL AND accuracy_m >= 0))
        )""")
    conn.execute("CREATE INDEX swarm_versions ON swarm_details(version_hash)")


def m54_stop_boundaries(conn):
    """Publish the inferred photo sequence and keep each owner decision separately."""
    _add_column(conn, "visits", "boundary_source", "TEXT NOT NULL DEFAULT 'inferred'")
    _script(conn, """
    CREATE TABLE stop_basis (
        media_id INTEGER PRIMARY KEY REFERENCES media_items(id) ON DELETE CASCADE,
        position INTEGER UNIQUE NOT NULL,
        group_key TEXT NOT NULL, group_size INTEGER NOT NULL CHECK(group_size>0),
        boundary_key TEXT UNIQUE
    );
    CREATE INDEX stop_by_group ON stop_basis(group_key);
    CREATE TABLE stop_edits (
        id INTEGER PRIMARY KEY, boundary_key TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('split','join','clear')),
        before_local TEXT NOT NULL, after_local TEXT NOT NULL,
        media_ids_json TEXT NOT NULL CHECK(json_valid(media_ids_json)),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        provenance TEXT NOT NULL DEFAULT 'user'
    );
    CREATE INDEX stop_edit_history ON stop_edits(boundary_key,id);
    CREATE VIEW current_stop_edits AS SELECT e.* FROM stop_edits e WHERE id=(
        SELECT max(id) FROM stop_edits i WHERE i.boundary_key=e.boundary_key)
    """)
    _track_revisions(conn, "stop_basis", "stop_edits")


def m55_plan_stay_reviews(conn):
    """An owner judgment is about a specific booking version and night interval."""
    _script(conn, """
    CREATE TABLE plan_stay_reviews (
        id INTEGER PRIMARY KEY,
        plan_key TEXT NOT NULL,
        first_event INTEGER NOT NULL,
        last_event INTEGER NOT NULL,
        arrival TEXT NOT NULL, departure TEXT NOT NULL,
        decision TEXT NOT NULL CHECK (decision IN ('stay','dismiss','clear')),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        provenance TEXT NOT NULL DEFAULT 'user'
    );
    CREATE INDEX plan_stay_review_history ON plan_stay_reviews(plan_key,id);
    CREATE VIEW current_plan_stay_reviews AS SELECT * FROM plan_stay_reviews a
        WHERE id=(SELECT max(b.id) FROM plan_stay_reviews b WHERE b.plan_key=a.plan_key)
    """)
    _track_revisions(conn, "plan_stay_reviews")


def m56_clock_edits(conn):
    """Keep owner corrections distinct from both imported and estimated offsets."""
    _script(conn, """
    CREATE TABLE photo_clock_edits (
        id INTEGER PRIMARY KEY, media_id INTEGER NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
        captured_local TEXT NOT NULL,
        offset_min INTEGER CHECK(offset_min BETWEEN -720 AND 840),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        provenance TEXT NOT NULL DEFAULT 'user'
    );
    CREATE INDEX photo_clock_history ON photo_clock_edits(media_id,id);
    CREATE VIEW current_clock_edits AS SELECT * FROM photo_clock_edits e
        WHERE id=(SELECT max(i.id) FROM photo_clock_edits i WHERE i.media_id=e.media_id);
    DROP VIEW moment_revision;
    CREATE VIEW moment_revision AS SELECT sum(revision) AS rev FROM revisions WHERE dataset IN (
        'media_items','tz_estimates','photo_clock_edits','visits','visit_media','moments','moment_media')
    """)
    _track_revisions(conn, "photo_clock_edits")


def m57_venue_preferences(conn):
    """Keep explicit owner choices independent of inferred links and check-in frequency."""
    _script(conn, """
    CREATE TABLE venue_preferences (
        id INTEGER PRIMARY KEY,
        venue_key BLOB NOT NULL,
        observation_id INTEGER REFERENCES checkin_observations(id) ON DELETE SET NULL,
        saved INTEGER NOT NULL CHECK(saved IN (0,1)),
        liked INTEGER NOT NULL CHECK(liked IN (0,1)),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        provenance TEXT NOT NULL DEFAULT 'user'
    );
    CREATE INDEX venue_preference_history ON venue_preferences(venue_key,id);
    CREATE INDEX venue_preference_source ON venue_preferences(observation_id);
    CREATE VIEW current_venue_preferences AS SELECT * FROM venue_preferences e
        WHERE id=(SELECT max(i.id) FROM venue_preferences i WHERE i.venue_key=e.venue_key)
    """)
    _track_revisions(conn, "venue_preferences")


def m58_checkin_decisions(conn):
    """Keep reviewed observations independent of the replaceable automatic links."""
    # Start the inferred branch with the smaller link table. For each
    # observed version of the same check-in, +o.id strips integer affinity
    # so SQLite can probe the partial expression index on JSON IDs.
    # Cast the output back to INTEGER for indexed joins from the timeline.
    _script(conn, """
    CREATE INDEX owner_named_stops ON visit_resolutions(json_extract(reasons_json,'$.checkin_id'))
        WHERE created_by='user' AND status='named' AND json_extract(reasons_json,'$.confirmed_checkin')=1;
    CREATE VIEW confirmed_checkin_links AS
        SELECT u.visit_id,json_extract(u.reasons_json,'$.checkin_id') AS checkin_id,
               json_extract(u.reasons_json,'$.distance_m') AS distance_m,
               json_extract(u.reasons_json,'$.gap_s') AS gap_s
        FROM visit_resolutions u
        WHERE u.created_by='user' AND u.status='named'
          AND json_extract(u.reasons_json,'$.confirmed_checkin')=1;
    CREATE VIEW rejected_checkin_links AS
        SELECT q.visit_id,c.provider,c.external_id
        FROM review_questions q JOIN checkin_observations c
          ON c.id=json_extract(q.answer,'$.rejected_checkin');
    CREATE VIEW current_visit_checkins AS
        SELECT u.visit_id,CAST(u.checkin_id AS INTEGER) AS checkin_id,l.place_id,
               coalesce(u.distance_m,l.distance_m) AS distance_m,
               coalesce(u.gap_s,l.gap_s) AS gap_s,'user' AS provenance
        FROM confirmed_checkin_links u LEFT JOIN visit_checkins l
          ON l.visit_id=u.visit_id AND l.checkin_id=u.checkin_id
        UNION ALL
        SELECT l.visit_id,l.checkin_id,l.place_id,l.distance_m,l.gap_s,l.provenance
        FROM visit_checkins l CROSS JOIN checkins c ON c.id=l.checkin_id
        WHERE NOT EXISTS (SELECT 1 FROM confirmed_checkin_links u WHERE u.visit_id=l.visit_id)
          AND NOT EXISTS (SELECT 1 FROM checkin_observations o
                          CROSS JOIN confirmed_checkin_links u ON u.checkin_id=+o.id
                          WHERE o.provider=c.provider AND o.external_id=c.external_id)
          AND NOT EXISTS (SELECT 1 FROM rejected_checkin_links q
                          WHERE q.visit_id=l.visit_id AND q.provider=c.provider AND q.external_id=c.external_id)
    """)


def m59_photo_text(conn):
    """A replaceable local retrieval index. Recover the actual reading from active evidence."""
    conn.execute("""CREATE TABLE photo_text_vectors (
        media_id INTEGER NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
        digest BLOB NOT NULL CHECK(length(digest)=32),
        encoder TEXT NOT NULL,
        dim INTEGER NOT NULL CHECK(dim>0),
        vector BLOB NOT NULL CHECK(length(vector)=dim*4),
        created_by TEXT NOT NULL,
        run_id INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY(media_id,digest)
    )""")
    _track_revisions(conn, "photo_text_vectors")


def m60_recurring_text(conn):
    """Query-side vectors from repeated source phrases, never from user searches."""
    conn.execute("""CREATE TABLE recurring_text_vectors (
        digest BLOB PRIMARY KEY NOT NULL,
        media_id INTEGER NOT NULL,
        vector BLOB NOT NULL CHECK(length(vector)>0 AND length(vector)%4=0),
        run_id INTEGER NOT NULL REFERENCES runs(id),
        FOREIGN KEY(media_id,digest) REFERENCES photo_text_vectors(media_id,digest) ON DELETE CASCADE
    )""")
    conn.execute("CREATE INDEX recurring_text_photo ON recurring_text_vectors(media_id)")
    _track_revisions(conn, "recurring_text_vectors")


def m61_photo_readers(conn):
    """Older rows identify their checkpoint only. Do not infer runs from timestamps."""
    for table in ("classifications", "extractions"):
        _add_column(conn, table, "created_by", "TEXT")
        _add_column(conn, table, "run_id", "INTEGER REFERENCES runs(id)")


MIGRATIONS = [
    (2, "runs table", m2_runs),
    (3, "media capture time columns", m3_media_time),
    (4, "versioned tz estimates in minutes", m4_tz_versioned),
    (5, "visit and trip UTC windows", m5_visit_utc),
    (6, "place alternate names and photo-level sign matches", m6_place_names),
    (7, "stops, home periods, away trips", m7_hierarchy),
    (8, "GPS 0,0 means no fix", m8_null_island),
    (9, "ranked review questions and reconcile weight sets", m9_review_ranking),
    (10, "stay local time and overnight flag", m10_stay_local_time),
    (11, "durable review question IDs", m11_review_identity),
    (12, "connection-local model views", m12_local_views),
    (13, "spatial place index and import attribution", m13_place_index),
    (14, "observed check-ins and completed sync cursors", m14_checkins),
    (15, "inferred visit check-in evidence", m15_visit_checkins),
    (16, "incremental stage revisions", m16_pipeline),
    (17, "reverse place and candidate lookup", m17_place_lookup),
    (18, "versioned itinerary observations", m18_itineraries),
    (19, "last full source sync coverage", m19_sync_coverage),
    (20, "versioned flight observations", m20_flights),
    (21, "owner label collection method", m21_label_collection),
    (22, "separate production and comparator evidence", m22_model_roles),
    (23, "source-aware track identity", m23_track_sources),
    (24, "latest sync total", m24_sync_latest),
    (25, "inferred links between venue providers", m25_place_links),
    (26, "saved segmentation prompts and verified region boxes", m26_regions),
    (27, "non-displacing check-in history", m27_checkin_history),
    (28, "owner lodging judgments per inferred night", m28_lodging_reviews),
    (29, "approximate trip areas from stops and local nights", m29_trip_segments),
    (30, "current source events by recorded date", m30_source_events),
    (31, "verified alternate paths for photo originals", m31_original_locations),
    (32, "visit radius lookup index", m32_visit_bounds),
    (33, "invalidate cached sign matches on place sector changes", m33_sector_changes),
    (34, "versioned photo descriptions and multi-label inferences", m34_descriptions),
    (35, "photo description revisions for owner search", m35_description_revision),
    (36, "time-based moments within visits", m36_moments),
    (37, "refresh similar shot groups after labeling or embedding", m37_burst_revisions),
    (38, "evidence by source import", m38_import_indexes),
    (39, "archive-specific import previews and check-in generation", m39_import_control),
    (40, "guard removed batches and preserve history-only sync revisions", m40_batch_guards),
    (41, "preserve photo IDs after source withdrawal", m41_photo_ids),
    (42, "prior directory listings and complete cell attribution", m42_directory_versions),
    (43, "stable place IDs and indexed file withdrawal", m43_place_ids),
    (44, "owner titles for trips with matching photos", m44_trip_names),
    (45, "owner decisions on private home periods", m45_home_reviews),
    (46, "versioned document readings for selected photos", m46_photo_documents),
    (47, "photo-anchored trip boundaries", m47_trip_boundaries),
    (48, "local video records and keyframes", m48_video_frames),
    (49, "unique Live Photo resource matches", m49_live_photos),
    (50, "private msgvault plan references", m50_mail_references),
    (51, "rail reservation route and service", m51_train_fields),
    (52, "Google Timeline visit estimates", m52_google_visits),
    (53, "private Swarm check-in positions and precise times", m53_swarm_downloads),
    (54, "owner boundaries between photos", m54_stop_boundaries),
    (55, "owner judgments on exact lodging plans", m55_plan_stay_reviews),
    (56, "owner photo UTC offsets", m56_clock_edits),
    (57, "explicit venue shortlists and likes", m57_venue_preferences),
    (58, "project owner check-in choices separately from inferred associations", m58_checkin_decisions),
    (59, "local vectors for active dish and caption readings", m59_photo_text),
    (60, "query encodings of recurring photo text", m60_recurring_text),
    (61, "photo reader versions and originating runs", m61_photo_readers),
]


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply pending steps in order; returns the versions applied."""
    conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY, name TEXT NOT NULL,
        applied_at TEXT NOT NULL DEFAULT (datetime('now')))""")
    conn.execute("INSERT OR IGNORE INTO schema_migrations (version, name) VALUES (1, 'baseline')")
    conn.commit()
    done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    applied = []
    level = conn.isolation_level
    conn.isolation_level = None  # explicit BEGIN/COMMIT around each step
    try:
        for version, name, step in MIGRATIONS:
            if version in done:
                continue
            conn.execute("BEGIN")
            try:
                step(conn)
                conn.execute("INSERT INTO schema_migrations (version, name) VALUES (?, ?)", (version, name))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            applied.append(version)
    finally:
        conn.isolation_level = level
    return applied


def version(conn) -> int:
    return conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
