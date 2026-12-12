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

import hashlib
import json
import math
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from itertools import accumulate
from pathlib import Path
from zoneinfo import ZoneInfo

from .geo import haversine_m
from .timeutil import overnight_instants, utc_ms, utc_naive

ACC_MAX_M = 200.0          # points worse than this are stored but not used for stays
STAY_RADIUS_M = 150.0
STAY_MIN_MINUTES = 20
STAY_EXIT_POINTS = 2       # consecutive points outside the radius that end a stay
STAY_MAX_GAP_H = 12        # a silent gap this long still continues a stay if the next point is inside
STAY_ALGO = "stay-v3(local-03,r=150m,min=20min,exit=2pts,gap<=12h,median,acc<=200m)"
CORRELATE_ALGO = "correlate-v1"
STAY_PREFIX = "stay-"


def _iso(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _wanderings_point(feature):
    geometry = feature["geometry"]
    properties = feature["properties"]
    coords = geometry["coordinates"]
    if (feature.get("type") != "Feature" or geometry.get("type") != "Point"
            or not isinstance(coords, list) or len(coords) != 2):
        raise ValueError
    lon, lat = coords
    timestamp = properties["ts"]
    if type(timestamp) is not int or any(
        type(x) not in (int, float) or not math.isfinite(x) or abs(x) > limit
        for x, limit in zip((lon, lat), (180, 90))
    ):
        raise ValueError
    accuracy = properties.get("acc")
    if accuracy is not None and (type(accuracy) not in (int, float) or not math.isfinite(accuracy) or accuracy < 0):
        raise ValueError
    return timestamp, _iso(timestamp), lat, lon, accuracy


def import_wanderings(conn, path: Path) -> dict:
    return import_bytes(conn, path.expanduser().read_bytes())


def import_bytes(conn, data) -> dict:
    from . import runs

    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    try:
        doc = json.loads(data)
        if doc.get("type") != "FeatureCollection" or not isinstance(doc.get("features"), list):
            raise ValueError
    except (AttributeError, ValueError, RecursionError):
        raise ValueError("Expected a Wanderings GeoJSON FeatureCollection") from None
    rows = []
    for n, feature in enumerate(doc["features"], 1):
        try:
            rows.append(_wanderings_point(feature))
        except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError):
            raise ValueError(f"Invalid Wanderings point at record {n}") from None
    with runs.atomic(conn) as conn:
        earlier = conn.execute("SELECT id FROM source_imports WHERE kind='wanderings' AND source_ref=?",
                               (digest,)).fetchone()
        import_id = earlier[0] if earlier else conn.execute(
            "INSERT INTO source_imports(kind,scope,source_ref) VALUES ('wanderings',?,?)",
            (f"Wanderings locations export ({len(rows)} points)", digest),
        ).lastrowid
        added = conn.executemany(
            """INSERT INTO location_records(ts_ms,recorded_at,lat,lon,accuracy_m,import_id,source)
               VALUES (?,?,?,?,?,?,'wanderings') ON CONFLICT(ts_ms,lat,lon,source) DO NOTHING""",
            ((*r, import_id) for r in rows),
        ).rowcount
    return {"points_in_file": len(rows), "new_points": added, "import_id": import_id}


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


def _local(ts_ms: int, zone: str) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).astimezone(ZoneInfo(zone))


def is_overnight(start_local: datetime, end_local: datetime) -> bool:
    """The stay contains a real local 03:00."""
    return next(overnight_instants(start_local, end_local), None) is not None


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
            start = end = None
            night = False
            if zone:
                a, b = _local(s[0][0], zone), _local(s[-1][0], zone)
                start, end = a.strftime("%Y-%m-%d %H:%M:%S"), b.strftime("%Y-%m-%d %H:%M:%S")
                night = is_overnight(a, b)
            conn.execute(
                "INSERT INTO stays (started_at, ended_at, started_local, ended_local, zone, overnight, center_lat, "
                "center_lon, point_count, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_iso(s[0][0]), _iso(s[-1][0]), start, end,
                 zone, int(night), lat, lon, n, STAY_ALGO))
            kept += 1
            overnight += night
        r.stats = {"raw_clusters": len(clusters), "stays_kept": kept, "overnight": overnight, "points_used": len(pts)}
    return r.stats


def _track(conn):
    return conn.execute(
        "SELECT DISTINCT ts_ms, lat, lon FROM location_records WHERE accuracy_m IS NULL OR accuracy_m <= ? ORDER BY ts_ms",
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
    from . import runs

    with runs.run(conn, "correlate", CORRELATE_ALGO) as run:
        run.stats = _correlate(conn)
    return run.stats


def _correlate(conn):
    track = _track(conn)
    ts_list = [p[0] for p in track]
    visits = conn.execute(
        "SELECT id, started_utc, ended_utc, center_lat, center_lon FROM visits "
        "WHERE center_lat IS NOT NULL AND center_lon IS NOT NULL AND started_utc IS NOT NULL AND ended_utc IS NOT NULL"
    ).fetchall()
    stays = [(utc_naive(s["started_at"]), utc_naive(s["ended_at"]), s) for s in conn.execute(
        "SELECT id, started_at, ended_at, center_lat, center_lon FROM stays ORDER BY started_at")]
    starts = [s[0] for s in stays]
    # Stays can overlap or nest. Prefix maxima remain sorted in either case.
    ends = list(accumulate((s[1] for s in stays), max))
    padding = timedelta(hours=2)

    conn.execute("DELETE FROM visit_stays")
    matched_visits, matched_stays = set(), set()
    links = 0
    for v in visits:
        vs, ve = utc_naive(v["started_utc"]), utc_naive(v["ended_utc"])
        first, stop = bisect_left(ends, vs - padding), bisect_right(starts, ve + padding)
        for ss, se, s in stays[first:stop]:
            if se < vs - padding:
                continue
            overlap = not (ve < ss or vs > se)
            d = haversine_m(v["center_lat"], v["center_lon"], s["center_lat"], s["center_lon"])
            if d <= 1000:
                conn.execute(
                    "INSERT OR IGNORE INTO visit_stays (visit_id, stay_id, center_distance_m, time_relation) VALUES (?, ?, ?, ?)",
                    (v["id"], s["id"], round(d, 1), "overlap" if overlap else "near"),
                )
                matched_visits.add(v["id"])
                matched_stays.add(s["id"])
                links += 1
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
