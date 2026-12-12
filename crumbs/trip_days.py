"""Owner trip dates from local stop starts, overnight evidence and in-window check-ins."""
from collections import Counter


def checkins(conn, trip):
    """The trip interval is UTC. The date displayed comes from each observation."""
    start, end = trip["started_utc"], trip["ended_utc"]
    if not start or not end or end < start:
        return None
    # Keep the indexed interval scan. A provider index alone reads the
    # entire account for each trip. Unary + excludes that index in SQLite.
    return [dict(row) for row in conn.execute("""
        SELECT id,provider,venue_name AS name,category,checked_utc,
               coalesce(displayed,checked_utc) AS time,
               CASE WHEN displayed IS NOT NULL THEN offset_min END AS offset_min
        FROM (
            SELECT *,datetime(checked_utc,printf('%+d minutes',offset_min)) AS displayed
            FROM checkins WHERE +provider='foursquare' AND checked_utc BETWEEN ? AND ?
        ) ORDER BY checked_utc,id""", (start, end))]


def outline(stops, observations, nights):
    visits = Counter()
    photos = Counter()
    for stop in stops:
        if day := stop["date"]:
            visits[day] += 1
            photos[day] += stop["photos"]
    checks = Counter(row["time"][:10] for row in observations or [])
    overnight = Counter(row["night"] for row in nights)
    return [{"day": day, "stops": visits[day], "photos": photos[day],
             "checkins": checks[day] if observations is not None else None, "nights": overnight[day]}
            for day in sorted(visits.keys() | checks.keys() | overnight.keys())]
