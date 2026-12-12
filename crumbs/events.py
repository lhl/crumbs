"""Owner calendar over the current observations, independent of visit grouping."""

from collections import Counter
from datetime import date

from . import google_timeline, itinerary, videos


def calendar(conn):
    """Local source dates when supplied. Keep GPS and offset-free check-ins on UTC dates."""
    conn.execute("SAVEPOINT calendar_read")
    try:
        days = {}
        counts, undated = Counter(), Counter()
        for source, kind, day, count in conn.execute("""
            SELECT source,kind,day,count(*) FROM source_events GROUP BY 1,2,3"""):
            counts[source] += count
            if not day:
                undated[source] += count
                continue
            group = {"photo": "photos", "gps_point": "gps", "checkin": "checkins", "video": "videos",
                     "timeline_visit": "timeline"}.get(kind, "travel")
            item = days.setdefault(day, {"key": day})
            item[group] = item.get(group, 0) + count
        for day, count in conn.execute("""SELECT coalesce(local_date,substr(started_at,1,10)),count(*)
                                          FROM visits GROUP BY 1"""):
            if day:
                days.setdefault(day, {"key": day})["visits"] = count
        return {"counts": dict(counts), "undated": dict(undated), "dated_days": len(days),
                "without_visits": sum("visits" not in d for d in days.values()),
                "days": [days[k] for k in sorted(days)]}
    finally:
        conn.execute("RELEASE calendar_read")


def on_day(conn, day):
    """Keep provider names and times but omit coordinates, provider IDs and paths."""
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("Expected YYYY-MM-DD")
    conn.execute("SAVEPOINT day_read")
    try:
        return _on_day(conn, day)
    finally:
        conn.execute("RELEASE day_read")


def _on_day(conn, day):
    photos, clips, checkins, travel = [], [], [], set()
    tracks = {}
    for row in conn.execute("""
        SELECT e.*,c.offset_min,c.venue_name,c.category,v.id AS visit_id,
               CASE WHEN e.kind='photo' AND e.precision='second' THEN
                   (SELECT offset_min FROM current_media_time WHERE media_id=e.record_id) END AS camera_offset,
               coalesce(v.local_date,substr(v.started_at,1,10)) AS visit_day
        FROM source_events e
        LEFT JOIN checkin_observations c ON e.kind='checkin' AND c.id=e.record_id
        LEFT JOIN visits v ON v.id=CASE WHEN e.kind='photo' THEN
            (SELECT min(visit_id) FROM visit_media WHERE media_id=e.record_id) END
        WHERE e.day=? ORDER BY e.local_time IS NULL,coalesce(e.local_time,e.utc),e.source,e.record_id""", (day,)):
        kind = row["kind"]
        if kind == "photo":
            photos.append({"media_id": row["record_id"], "visit_id": row["visit_id"], "visit_day": row["visit_day"],
                           "captured_local": row["local_time"] or day, "utc": row["utc"],
                           "precision": row["precision"], "time_source": row["time_source"],
                           "offset_min": row["camera_offset"], "tz_source": row["zone_source"]})
        elif kind == "video":
            clips.append(row["record_id"])
        elif kind == "checkin":
            checkins.append({"id": row["record_id"], "provider": row["source"],
                             "name": row["venue_name"], "category": row["category"],
                             "time": row["local_time"] or row["utc"], "checked_utc": row["utc"],
                             "offset_min": row["offset_min"] if row["local_time"] else None})
        elif kind == "gps_point":
            track = tracks.setdefault(row["source"], {"source": row["source"], "count": 0, "first_utc": row["utc"]})
            track["count"] += 1
            track["last_utc"] = row["utc"]
        elif kind != "timeline_visit":
            travel.add((row["source"], row["record_id"]))
    plans = [e for e in itinerary.events(conn) if (e["provider"], e["id"]) in travel] if travel else []
    checkins.sort(key=lambda r: r["checked_utc"])
    return {"photos": photos, "videos": videos.summaries(conn, clips), "checkins": checkins,
            "tracks": list(tracks.values()), "travel": plans, "timeline": google_timeline.on_day(conn, day)}
