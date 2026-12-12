"""Approximate trip legs from photo stops and overnight location observations.

Use a fixed first point for each leg so a chain of short hops cannot turn
a whole road trip into a single city. An unknown area interrupts the leg.
"""

from collections import Counter, defaultdict
from datetime import timedelta

from . import geo, lodging, runs, tz
from .timeutil import utc_naive

RADIUS_M = 25_000
GAP_HOURS = 36
ALGO = "segments-v1(anchor25km,gap36h,overnight,local-days)"


def _point(row, start, end, day, night_key=None):
    lat, lon = row["center_lat"], row["center_lon"]
    hit = geo.locate(lat, lon) if lat is not None and lon is not None else None
    label = country = level = zone = None
    if lat is not None and lon is not None and hit and hit["distance_m"] <= 40000:
        level = "city" if hit["city"] and hit["distance_m"] <= 15000 else "region"
        label = hit[level]
        if label:
            country = hit["country_code"]
            zone = row["zone"] if night_key else tz.zone_at(lat, lon)
    return {"start": start, "end": end, "day": day, "lat": lat, "lon": lon,
            "area": label, "level": level if label else None, "country": country, "zone": zone,
            "source_id": row["id"], "night_key": night_key}


def _together(first, prev, p):
    if utc_naive(p["start"]) - utc_naive(prev["end"]) > timedelta(hours=GAP_HOURS):
        return False
    if not first["area"] or not p["area"]:
        return not first["area"] and not p["area"]
    return (first["country"] == p["country"] and first["zone"] == p["zone"]
            and geo.haversine_m(first["lat"], first["lon"], p["lat"], p["lon"]) <= RADIUS_M)


def _legs(points):
    leg = []
    for p in sorted(points, key=lambda p: p["start"]):
        if leg and not _together(leg[0], leg[-1], p):
            yield leg
            leg = []
        leg.append(p)
    if leg:
        yield leg


def _name(leg):
    if not leg[0]["area"]:
        return None, None, "unknown"
    # Name the area by the most frequent overnight town when available.
    # The overnight point is a recorded location, independent of any hotel claim.
    nights = [p for p in leg if p["night_key"]]
    counts = Counter((p["area"], p["level"]) for p in nights or leg)
    (area, level), _ = counts.most_common(1)[0]
    return area, level, "overnight" if nights else "stops"


def build(conn):
    params = {"radius_m": RADIUS_M, "gap_hours": GAP_HOURS, "names": "GeoNames offline"}
    with runs.run(conn, "segments", ALGO, params) as run, runs.atomic(conn):
        revision = conn.execute("SELECT rev FROM segment_revision").fetchone()[0]
        own, args = runs.owned("segments-")
        conn.execute(f"DELETE FROM trip_segments WHERE {own}", args)
        trips = defaultdict(list)
        stats = dict(segments=0, unknown=0, visits=0, nights=0, untimed=0)
        for row in conn.execute("""SELECT tv.trip_id, v.* FROM trip_visits tv JOIN visits v ON v.id=tv.visit_id
                                   ORDER BY tv.trip_id,v.started_utc,v.id"""):
            if not row["started_utc"] or not row["ended_utc"]:
                stats["untimed"] += 1
                continue
            day = row["local_date"] or (row["started_at"] or "")[:10] or None
            trips[row["trip_id"]].append(_point(row, row["started_utc"], row["ended_utc"], day))
            stats["visits"] += 1
        for trip_id, key, day, stamp, stay in lodging.trip_nights(conn):
            trips[trip_id].append(_point(stay, stamp, stamp, day, key))
            stats["nights"] += 1
        for trip_id, points in trips.items():
            for position, leg in enumerate(_legs(points), 1):
                area, level, basis = _name(leg)
                first = leg[0]
                # An after-midnight photo can precede the previous evening's 03:00 marker.
                days = [p["day"] for p in leg if p["day"]]
                sid = conn.execute("""INSERT INTO trip_segments(trip_id,position,started_utc,ended_utc,
                    first_day,last_day,zone,area,level,country,confidence,basis,revision,run_id,created_by)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (trip_id, position, first["start"], max(p["end"] for p in leg),
                     min(days, default=None), max(days, default=None),
                     first["zone"], area, level, first["country"], "approximate" if area else "unknown",
                     basis, revision, run.id, ALGO)).lastrowid
                conn.executemany("INSERT INTO segment_visits(segment_id,visit_id) VALUES (?,?)",
                                 [(sid, p["source_id"]) for p in leg if not p["night_key"]])
                conn.executemany("INSERT INTO segment_nights(segment_id,stay_id,night_key,night) VALUES (?,?,?,?)",
                                 [(sid, p["source_id"], p["night_key"], p["day"]) for p in leg if p["night_key"]])
                stats["segments"] += 1
                stats["unknown"] += area is None
        run.stats = stats
    return stats


def outline(conn, trip_id):
    """Owner summary. Map only named legs with a timed photo stop, never a dwell position."""
    rows = conn.execute("""
        SELECT s.id,position,first_day,last_day,zone,area,level,country,basis,s.confidence,s.created_by,
          round(v.center_lon,1) AS x, round(v.center_lat,1) AS y,
          (SELECT count(*) FROM segment_visits WHERE segment_id=s.id) AS visits,
          (SELECT count(*) FROM segment_nights WHERE segment_id=s.id) AS nights,
          (SELECT count(*) FROM segment_nights n JOIN current_lodging_reviews r ON r.night_key=n.night_key
             WHERE n.segment_id=s.id AND r.decision='stay') AS confirmed
        FROM current_trip_segments s LEFT JOIN visits v ON v.id=(
            SELECT p.id FROM segment_visits m JOIN visits p ON p.id=m.visit_id
            WHERE m.segment_id=s.id AND s.area IS NOT NULL
            ORDER BY p.started_utc,p.id LIMIT 1)
        WHERE s.trip_id=? ORDER BY position""", (trip_id,))
    legs = []
    for row in rows:
        leg = dict(row)
        x, y = leg.pop("x"), leg.pop("y")
        leg["point"] = [x, y] if x is not None and y is not None else None
        legs.append(leg)
    return legs
