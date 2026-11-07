"""Location-history import, stay derivation, and photo cross-correlation.

Input: a Wanderings GeoJSON export (epoch-ms points with accuracy). Points
are stored raw and `observed`; everything derived (stays, visit matches) is
versioned `inferred` with the algorithm in `created_by`.

Best uses of this source, in order:
1. Corroborate photo visits (a dwell at the same time/place is independent
   evidence a visit happened, and the dwell center is usually a better
   position than a sampled photo's GPS).
2. Surface "dark visits" — stays with no photos — so recommendations are
   not limited to what was photographed.
3. Check timezone inference (tz.py): the track is UTC, so a camera whose
   clock was not on local time shows up as photos that only meet the
   track at a different offset.
"""

import json
import math
from bisect import bisect_left
from datetime import datetime, timezone
from pathlib import Path

from .timeutil import utc_ms, utc_naive

ACC_MAX_M = 200.0          # points worse than this are stored but not used for stays
STAY_RADIUS_M = 150.0
STAY_MIN_MINUTES = 20
STAY_ALGO = "stay-v1(r=150m,min=20min,acc<=200m)"


def _iso(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def import_wanderings(conn, path: Path) -> dict:
    data = json.loads(path.read_text())
    feats = data["features"]
    cur = conn.execute(
        "INSERT INTO source_imports (kind, scope, source_ref) VALUES ('wanderings', ?, ?)",
        (f"Wanderings locations export ({len(feats)} points)", str(path)),
    )
    import_id = cur.lastrowid
    rows = []
    for f in feats:
        lon, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        rows.append((int(p["ts"]), _iso(int(p["ts"])), lat, lon, p.get("acc"), import_id))
    # Dedupe on (ts, lat, lon) — the same key the Muse-side ingest tool
    # uses — so re-importing an overlapping export is a no-op for old points.
    before = conn.execute("SELECT COUNT(*) FROM location_records").fetchone()[0]
    conn.executemany(
        "INSERT OR IGNORE INTO location_records (ts_ms, recorded_at, lat, lon, accuracy_m, import_id, source) "
        "VALUES (?, ?, ?, ?, ?, ?, 'wanderings')",
        rows,
    )
    conn.commit()
    after = conn.execute("SELECT COUNT(*) FROM location_records").fetchone()[0]
    return {"points_in_file": len(rows), "new_points": after - before, "import_id": import_id}


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371000.0 * 2 * math.asin(math.sqrt(h))


def derive_stays(conn) -> dict:
    """Greedy dwell clustering over accuracy-filtered points in time order:
    a stay grows while points stay within STAY_RADIUS_M of its running center;
    it is kept when it spans at least STAY_MIN_MINUTES."""
    conn.execute("DELETE FROM visit_stays")
    conn.execute("DELETE FROM stays WHERE created_by = ?", (STAY_ALGO,))
    pts = conn.execute(
        "SELECT ts_ms, lat, lon FROM location_records WHERE accuracy_m IS NULL OR accuracy_m <= ? ORDER BY ts_ms",
        (ACC_MAX_M,),
    ).fetchall()
    stays, current = [], []
    center = None
    for ts, lat, lon in pts:
        if center is not None and haversine_m(center[0], center[1], lat, lon) <= STAY_RADIUS_M:
            current.append((ts, lat, lon))
            n = len(current)
            center = (sum(p[1] for p in current) / n, sum(p[2] for p in current) / n)
        else:
            if current:
                stays.append(current)
            current, center = [(ts, lat, lon)], (lat, lon)
    if current:
        stays.append(current)
    kept = 0
    for s in stays:
        span_min = (s[-1][0] - s[0][0]) / 60000.0
        if span_min < STAY_MIN_MINUTES:
            continue
        n = len(s)
        conn.execute(
            "INSERT INTO stays (started_at, ended_at, center_lat, center_lon, point_count, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (_iso(s[0][0]), _iso(s[-1][0]), sum(p[1] for p in s) / n, sum(p[2] for p in s) / n, n, STAY_ALGO),
        )
        kept += 1
    conn.commit()
    return {"raw_clusters": len(stays), "stays_kept": kept, "points_used": len(pts)}


def _track(conn):
    return conn.execute(
        "SELECT ts_ms, lat, lon FROM location_records WHERE accuracy_m IS NULL OR accuracy_m <= ? ORDER BY ts_ms",
        (ACC_MAX_M,),
    ).fetchall()


def track_position_at(track, ts_list, ts_ms):
    """Linear-interpolated track position at a UTC instant (None outside range)."""
    i = bisect_left(ts_list, ts_ms)
    if i == 0 or i >= len(track):
        return None
    (t0, la0, lo0), (t1, la1, lo1) = track[i - 1], track[i]
    if t1 == t0:
        return la0, lo0
    f = (ts_ms - t0) / (t1 - t0)
    return la0 + (la1 - la0) * f, lo0 + (lo1 - lo0) * f


def correlate(conn) -> dict:
    """Match photo visits to stays (time overlap or within 2h, centers within
    1 km) on their UTC windows, and measure photo/track agreement on each
    photo's UTC instant (`current_media_time`)."""
    track = _track(conn)
    ts_list = [p[0] for p in track]
    visits = conn.execute(
        "SELECT id, started_utc, ended_utc, center_lat, center_lon FROM visits "
        "WHERE center_lat IS NOT NULL AND started_utc IS NOT NULL"
    ).fetchall()
    stays = conn.execute("SELECT id, started_at, ended_at, center_lat, center_lon FROM stays").fetchall()

    conn.execute("DELETE FROM visit_stays")
    matched_visits, matched_stays = set(), set()
    links = 0
    for v in visits:
        vs, ve = utc_naive(v["started_utc"]), utc_naive(v["ended_utc"])
        for s in stays:
            ss, se = utc_naive(s["started_at"]), utc_naive(s["ended_at"])
            overlap = not (ve < ss or vs > se)
            near = not overlap and (abs((ss - ve).total_seconds()) <= 7200 or abs((vs - se).total_seconds()) <= 7200)
            if not (overlap or near):
                continue
            d = haversine_m(v["center_lat"], v["center_lon"], s["center_lat"], s["center_lon"])
            if d <= 1000:
                conn.execute(
                    "INSERT OR IGNORE INTO visit_stays (visit_id, stay_id, center_distance_m, time_relation) VALUES (?, ?, ?, ?)",
                    (v["id"], s["id"], round(d, 1), "overlap" if overlap else "near"),
                )
                matched_visits.add(v["id"]); matched_stays.add(s["id"]); links += 1
    conn.commit()

    photos = conn.execute(
        "SELECT t.utc, m.gps_lat, m.gps_lon FROM current_media_time t JOIN media_items m ON m.id = t.media_id "
        "WHERE m.gps_lat IS NOT NULL AND t.utc IS NOT NULL"
    ).fetchall()
    agree = within = 0
    for p in photos:
        pos = track_position_at(track, ts_list, utc_ms(p["utc"]))
        if pos is None:
            continue
        within += 1
        if haversine_m(p["gps_lat"], p["gps_lon"], pos[0], pos[1]) <= 1000:
            agree += 1
    return {
        "visits": len(visits), "visits_matched_to_stay": len(matched_visits), "links": links,
        "stays": len(stays), "stays_without_visit": len(stays) - len(matched_stays),
        "photos_with_track_position": within, "photos_agreeing_within_1km": agree,
        "note": "UTC windows (recorded or estimated offsets); dwell stays are the specific subset - track-presence within the visit window is the broader corroboration",
    }
