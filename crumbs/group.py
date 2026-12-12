"""Deterministic grouping (REC-01 v2): stops, days, home, and trips.

No model involved; derived rows are regenerated per run (runs.py), and user
answers come back through `corrections`. Levels (AUDIT FEAT-SCH-01, the
part that exists today):

- **Visit = one stop** (AUDIT BUG-11). Photos in UTC order (current_media_time)
  stay in the current stop while the gap from the previous photo is at most
  STOP_GAP_MIN and, for photos with GPS, they are within STOP_RADIUS_M of
  the stop's median position. A photo without GPS joins the current stop
  when the time gap allows. A day of sightseeing and three meals is now
  several stops, so a stop's center is one place, not an average of venues.
- **Day** = a visit's `local_date` (the camera's wall-clock date).
- **Home periods** (home.py): where you sleep, by month.
- **Trip = a run of away-from-home days** (AUDIT BUG-12): days with
  something observed more than home.AWAY_KM from that day's home, merged
  across at most MAX_GAP_DAYS days with no observations (a home day ends a
  trip). Visits on a trip's interior days belong to it; on its first and
  last day, only visits from the first away observation to the last one.
  Life at home is not a trip. Trips are named offline from GeoNames (geo.py):
  the towns with the most days, then the countries.

Photos with no time of day (folder dates) or no UTC offset cannot be
grouped and are reported, not silently dropped.
"""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import json

from . import corrections, home, runs, stop_boundaries, trip_boundaries
from .geo import haversine_m, locate

STOP_GAP_MIN = 60
STOP_RADIUS_M = 300
MAX_GAP_DAYS = 2
STOPS_ALGO = f"group-v4(stop={STOP_GAP_MIN}min/{STOP_RADIUS_M}m,owner-boundaries)"
TRIPS_ALGO = f"group-trips-v2(daily-away>{home.AWAY_KM:g}km,gap={MAX_GAP_DAYS},owner-boundaries)+{home.ALGO}"
STOP_PARAMS = {"stop_gap_min": STOP_GAP_MIN, "stop_radius_m": STOP_RADIUS_M}
TRIP_PARAMS = {"away_km": home.AWAY_KM, "max_gap_days": MAX_GAP_DAYS}
PREFIX = "group-"


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def group_all(conn) -> dict:
    """The standalone group command still publishes stops and trips together."""
    with runs.run(conn, "group", STOPS_ALGO + "+" + TRIPS_ALGO, STOP_PARAMS | TRIP_PARAMS) as r, runs.atomic(conn):
        r.stats = _group(conn) | _build_trips(conn)
    return r.stats


def build_stops(conn):
    with runs.run(conn, "group", STOPS_ALGO, STOP_PARAMS) as r, runs.atomic(conn):
        r.stats = _group(conn)
    return r.stats


def build_trips(conn):
    with runs.run(conn, "trips", TRIPS_ALGO, TRIP_PARAMS) as r, runs.atomic(conn):
        _clear_trips(conn)
        r.stats = _build_trips(conn)
    return r.stats


def _clear_trips(conn):
    own, p = runs.owned(PREFIX)
    conn.execute("DELETE FROM trip_basis")
    conn.execute(f"DELETE FROM trip_visits WHERE trip_id IN (SELECT id FROM trips WHERE {own})", p)
    conn.execute(f"DELETE FROM trips WHERE {own}", p)


def clear_derived(conn) -> None:
    # Every grouping version's rows go (runs.py convention). Children that
    # reference visits are rebuilt by later stages (candidates, correlate,
    # reconcile); user answers are kept in `corrections` and re-projected.
    corrections.backfill(conn)
    conn.execute("DELETE FROM stop_basis")
    own, p = runs.owned(PREFIX)
    for child in ("visit_checkins", "visit_place_candidates", "visit_stays", "visit_resolutions", "review_questions"):
        conn.execute(f"DELETE FROM {child} WHERE visit_id IN (SELECT id FROM visits WHERE {own})", p)
    _clear_trips(conn)
    conn.execute(f"DELETE FROM visit_media WHERE visit_id IN (SELECT id FROM visits WHERE {own})", p)
    conn.execute(f"DELETE FROM visits WHERE {own}", p)


def stops(rows) -> list[list]:
    """Split UTC-ordered photo rows (utc, gps_lat, gps_lon) into stops."""
    out: list[list] = []
    cur: list = []
    lats: list = []
    lons: list = []
    prev_t = None
    for r in rows:
        t = datetime.fromisoformat(r["utc"])
        split = prev_t is not None and (t - prev_t) > timedelta(minutes=STOP_GAP_MIN)
        if not split and r["gps_lat"] is not None and lats:
            center = (_median(lats), _median(lons))
            split = haversine_m(center[0], center[1], r["gps_lat"], r["gps_lon"]) > STOP_RADIUS_M
        if split and cur:
            out.append(cur)
            cur, lats, lons = [], [], []
        cur.append(r)
        if r["gps_lat"] is not None:
            lats.append(r["gps_lat"])
            lons.append(r["gps_lon"])
        prev_t = t
    if cur:
        out.append(cur)
    return out


def _group(conn) -> dict:
    rows = conn.execute(
        "SELECT m.id, t.local, t.utc, m.gps_lat, m.gps_lon FROM current_media_time t "
        "JOIN media_items m ON m.id = t.media_id WHERE t.utc IS NOT NULL ORDER BY t.utc, m.id"
    ).fetchall()
    untimed = conn.execute(
        "SELECT COUNT(*) FROM media_items WHERE captured_local IS NULL OR captured_precision != 'second'"
    ).fetchone()[0]
    no_offset = conn.execute(
        "SELECT COUNT(*) FROM current_media_time WHERE precision = 'second' AND utc IS NULL"
    ).fetchone()[0]
    clear_derived(conn)

    visits = stop_boundaries.project(conn, stops(rows))
    for span in visits:
        _insert_stop(conn, span)

    from .reconcile import ALGO as QUESTION_ALGO

    projected = corrections.reproject(conn, QUESTION_ALGO)
    sizes = [len(v.members) for v in visits]
    return {
        "visits": len(visits), "untimed_photos": untimed, "timed_without_offset": no_offset,
        "visit_size_median": _median(sizes) if sizes else 0, "visit_size_max": max(sizes) if sizes else 0,
        "single_photo_visits": sum(1 for s in sizes if s == 1),
        "days_with_visits": len({v.members[0]["local"][:10] for v in visits}), "user_corrections": projected,
        "owner_stops": sum(v.edited for v in visits),
    }


def _insert_stop(conn, span, visit_id=None):
    s = span.members
    lats = [r["gps_lat"] for r in s if r["gps_lat"] is not None]
    lons = [r["gps_lon"] for r in s if r["gps_lon"] is not None]
    cur = conn.execute(
        "INSERT INTO visits (started_at, ended_at, started_utc, ended_utc, local_date, center_lat, center_lon, "
        "photo_count, created_by, boundary_source, id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (s[0]["local"], s[-1]["local"], s[0]["utc"], s[-1]["utc"], s[0]["local"][:10],
         _median(lats) if lats else None, _median(lons) if lons else None, len(s), STOPS_ALGO,
         "owner" if span.edited else "inferred", visit_id))
    conn.executemany("INSERT INTO visit_media (visit_id, media_id) VALUES (?, ?)",
                     [(cur.lastrowid, r["id"]) for r in s])
    return cur.lastrowid


def replace_stops(batch: runs.Batch, visit_ids):
    """Only for an owner edit against a current basis, inside refresh_stop_edit."""
    from .reconcile import ALGO as QUESTION_ALGO

    with runs.run(batch, "group", STOPS_ALGO, {"edit": True}) as run:
        if not visit_ids:
            # Clearing an already detached decision leaves the basis intact.
            run.stats = {"replaced": 0}
            return [], run.stats
        spans = stop_boundaries.regroup(batch, visit_ids)
        if len(spans) + len(visit_ids) != 3:
            raise stop_boundaries.StaleBoundary
        corrections.backfill(batch)
        _clear_trips(batch)
        first = batch.execute("SELECT max(id)+1 FROM visits").fetchone()[0]
        for table in ("visit_checkins", "visit_stays", "visit_resolutions", "review_questions",
                      "visit_place_candidates", "visit_media", "visits"):
            field = "id" if table == "visits" else "visit_id"
            batch.execute(f"DELETE FROM {table} WHERE {field} IN (SELECT value FROM json_each(?))",
                          (json.dumps(visit_ids),))
        added = [_insert_stop(batch, span, first+i) for i, span in enumerate(spans)]
        run.stats = {"replaced": len(visit_ids), "added": len(added),
                     "user_corrections": corrections.reproject(batch, QUESTION_ALGO, added)}
    return added, run.stats


def _build_trips(conn):
    own, params = runs.owned(PREFIX)
    visits = list(conn.execute(f"""SELECT id,started_at,ended_at,started_utc AS start_utc,ended_utc AS end_utc,
        local_date,center_lat AS lat,center_lon AS lon,photo_count FROM visits WHERE {own}
        ORDER BY started_utc,id""", params))
    obs = home.observations(conn)
    periods = home.detect_periods(obs)
    home.write_periods(conn, periods)
    homes = home.active_index(conn)
    return {"home_periods": len(periods), "active_home_periods": len(homes.periods),
            **_trips(conn, visits, obs, homes)}


def _trips(conn, visits, obs, homes: home.HomeIndex) -> dict:
    if not homes.periods:
        return {"trips": 0, "trip_note": "no home period found: trips need a home to be away from"}
    # Farthest observation from home per local day, and when (UTC) the day was away.
    far: dict[str, float] = defaultdict(float)
    seen_days: set[str] = set()
    away_visits = set()

    def note(day: str, lat, lon):
        h = homes.at(day)
        assert h is not None  # Empty home indexes return before trip assembly.
        seen_days.add(day)
        distance = haversine_m(h["center_lat"], h["center_lon"], lat, lon) / 1000.0
        far[day] = max(far[day], distance)
        return distance

    for v in visits:
        if v["lat"] is not None and note(v["local_date"], v["lat"], v["lon"]) > home.AWAY_KM:
            away_visits.add(v["id"])
    for local, lat, lon in obs:
        note(local.date().isoformat(), lat, lon)

    away_days = sorted(d for d in seen_days if far[d] > home.AWAY_KM)
    runs_: list[list[str]] = []
    for d in away_days:
        if runs_:
            last = date.fromisoformat(runs_[-1][-1])
            gap = [(last + timedelta(days=i)).isoformat() for i in range(1, (date.fromisoformat(d) - last).days)]
            if len(gap) <= MAX_GAP_DAYS and not any(g in seen_days for g in gap):
                runs_[-1].append(d)
                continue
        runs_.append([d])

    by_day: dict[str, list] = defaultdict(list)
    for v in visits:
        by_day[v["local_date"]].append(v)
    inferred = []
    for days in runs_:
        first, last = days[0], days[-1]
        span = [(date.fromisoformat(first) + timedelta(days=i)).isoformat()
                for i in range((date.fromisoformat(last) - date.fromisoformat(first)).days + 1)]
        cand = [v for d in span for v in by_day.get(d, [])]
        # A move can put a different home on the last day. Keep the starting
        # period as context, but use each stop's own baseline for the boundaries.
        away = [v for v in cand if v["id"] in away_visits]
        if not away:
            continue  # away only by the location track: no photos to put in a trip
        t0, t1 = min(v["start_utc"] for v in away), max(v["end_utc"] for v in away)
        members = [v for v in cand if (v["local_date"] not in (first, last)) or (t0 <= v["start_utc"] <= t1)]
        members.sort(key=lambda v: v["start_utc"])
        inferred.append(trip_boundaries.Span(members, first, last))

    trips = trip_boundaries.project(conn, inferred)
    for trip in trips:
        members = trip.members
        away = [v for v in members if v["id"] in away_visits]
        days_count = (date.fromisoformat(trip.last) - date.fromisoformat(trip.first)).days + 1
        distance = max((km for day, km in far.items() if trip.first <= day <= trip.last), default=0)
        h = homes.at(trip.first)
        assert h is not None
        cur = conn.execute(
            """INSERT INTO trips (name, started_at, ended_at, started_utc, ended_utc, days, away_km,
                                 home_period_id, created_by, boundary_source) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (trip_name(away), members[0]["started_at"], members[-1]["ended_at"],
             members[0]["start_utc"], members[-1]["end_utc"], days_count,
             round(distance, 1), h.get("id"), TRIPS_ALGO, "owner" if trip.edited else "inferred"))
        conn.executemany("INSERT INTO trip_visits (trip_id, visit_id) VALUES (?, ?)",
                         [(cur.lastrowid, v["id"]) for v in members])
    in_trip = conn.execute(
        "SELECT COUNT(*) FROM trip_visits tv JOIN trips t ON t.id = tv.trip_id WHERE t.created_by = ?", (TRIPS_ALGO,)
    ).fetchone()[0]
    return {"trips": len(trips), "away_days": len(away_days), "visits_in_trips": in_trip,
            "visits_at_home": len(visits) - in_trip}


def trip_name(away_visits) -> str | None:
    """'Kyoto, Osaka · Japan' from the towns with the most days (offline)."""
    days: dict[tuple, set] = defaultdict(set)
    photos: Counter = Counter()
    countries: Counter = Counter()
    for v in away_visits:
        loc = locate(v["lat"], v["lon"])
        if not loc or not loc["city"]:
            continue
        key = (loc["city"], loc["country"])
        days[key].add(v["local_date"])
        photos[key] += v["photo_count"]
        countries[loc["country"]] += v["photo_count"]
    if not days:
        return None
    top = sorted(days, key=lambda k: (-len(days[k]), -photos[k]))[:3]
    names = []
    for city, _ in top:
        if city not in names:
            names.append(city)
    return f"{', '.join(names)} · {' / '.join(c for c, _ in countries.most_common(2))}"
