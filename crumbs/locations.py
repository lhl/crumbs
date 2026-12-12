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
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .timeutil import utc_ms, utc_naive

ACC_MAX_M = 200.0          # points worse than this are stored but not used for stays
STAY_RADIUS_M = 150.0
STAY_MIN_MINUTES = 20
STAY_EXIT_POINTS = 2       # consecutive points outside the radius that end a stay
STAY_MAX_GAP_H = 12        # a silent gap this long still continues a stay if the next point is inside
STAY_ALGO = "stay-v2(r=150m,min=20min,exit=2pts,gap<=12h,median,acc<=200m)"
STAY_PREFIX = "stay-"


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


def dwell_clusters(pts) -> list[list]:
    """Stays from time-ordered (ts_ms, lat, lon) points (AUDIT BUG-16).

    - The anchor is the median position of the stay so far, so a slow walk
      cannot drag it along the way a running mean did.
    - Hysteresis: one point outside the radius (a noisy fix) does not end the
      stay; STAY_EXIT_POINTS consecutive outside points do, and those points
      start the next candidate stay.
    - Gap tolerance: the track logs movement, so sitting still produces few
      points; a silent gap up to STAY_MAX_GAP_H continues the stay when the
      next point is still inside the radius (a night in a hotel).
    """
    from statistics import median

    clusters: list[list] = []
    cur: list = []
    outside: list = []
    it = iter(pts)
    pending: list = []  # outside points to re-read (at most STAY_EXIT_POINTS)
    while True:
        p = pending.pop(0) if pending else next(it, None)
        if p is None:
            break
        if not cur:
            cur = [p]
            continue
        a = (median(x[1] for x in cur), median(x[2] for x in cur))
        inside = haversine_m(a[0], a[1], p[1], p[2]) <= STAY_RADIUS_M
        gap_ok = (p[0] - cur[-1][0]) <= STAY_MAX_GAP_H * 3600_000
        if inside and gap_ok:
            outside = []  # a lone outlier between inside points is dropped
            cur.append(p)
            continue
        if inside:  # back at the same place after a long silence: a new stay
            clusters.append(cur)
            cur, outside = [p], []
            continue
        outside.append(p)
        if len(outside) >= STAY_EXIT_POINTS:
            clusters.append(cur)
            cur = []
            pending = outside + pending  # re-read the outside points as the start of what follows
            outside = []
    if cur:
        clusters.append(cur)
    return clusters


def _local(ts_ms: int, zone: str | None) -> datetime:
    from .tz import zone_offset_min

    utc = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).replace(tzinfo=None)
    return utc + timedelta(minutes=zone_offset_min(zone, utc) if zone else 0)


def is_overnight(start_local: datetime, end_local: datetime) -> bool:
    """The stay contains a local 03:00."""
    three = start_local.replace(hour=3, minute=0, second=0, microsecond=0)
    if start_local > three:
        three += timedelta(days=1)
    return three <= end_local


def derive_stays(conn) -> dict:
    """Dwell stays (>= STAY_MIN_MINUTES within STAY_RADIUS_M) from the track."""
    from . import runs
    from .tz import zone_at

    with runs.run(conn, "stays", STAY_ALGO) as r:
        conn.execute("DELETE FROM visit_stays")
        conn.execute("DELETE FROM stays WHERE created_by LIKE ?", (STAY_PREFIX + "%",))
        pts = _track(conn)
        clusters = dwell_clusters(pts)
        kept = overnight = 0
        for s in clusters:
            if (s[-1][0] - s[0][0]) / 60000.0 < STAY_MIN_MINUTES:
                continue
            n = len(s)
            lat, lon = sum(p[1] for p in s) / n, sum(p[2] for p in s) / n
            zone = zone_at(lat, lon)
            a, b = _local(s[0][0], zone), _local(s[-1][0], zone)
            night = is_overnight(a, b)
            conn.execute(
                "INSERT INTO stays (started_at, ended_at, started_local, ended_local, zone, overnight, center_lat, "
                "center_lon, point_count, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_iso(s[0][0]), _iso(s[-1][0]), a.strftime("%Y-%m-%d %H:%M:%S"), b.strftime("%Y-%m-%d %H:%M:%S"),
                 zone, int(night), lat, lon, n, STAY_ALGO))
            kept += 1
            overnight += night
        conn.commit()
        r.stats = {"raw_clusters": len(clusters), "stays_kept": kept, "overnight": overnight, "points_used": len(pts)}
    return r.stats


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
                matched_visits.add(v["id"])
                matched_stays.add(s["id"])
                links += 1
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
