"""Explain a gap in photo stops with a recorded flight interval. Owner views only."""

from bisect import bisect_right
from datetime import datetime

from . import flighty, geo

MAX_GAP_SECONDS = 12 * 3600
RADIUS_M = 50_000


def _stop(stop, trip_id, airport, opposite, gap):
    if gap < 0 or gap > MAX_GAP_SECONDS or stop["trip_id"] not in (trip_id, None):
        return None
    lat, lon = stop["center_lat"], stop["center_lon"]
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == lon == 0):
        return None
    distance = geo.haversine_m(lat, lon, *airport)
    if distance > RADIUS_M or distance >= geo.haversine_m(lat, lon, *opposite):
        return None
    return {"visit_id": stop["id"], "in_trip": stop["trip_id"] is not None,
            "gap_seconds": int(gap), "distance_km": round(distance / 1000, 1)}


def endpoints(event):
    """Resolve one complete flight interval. Never mix scheduled and actual endpoints."""
    if (event["kind"] != "flight" or not event["starts_utc"] or not event["ends_utc"]
            or event["status"] in {"cancelled", "tentative"}
            or (event["provider"] == "msgvault" and event["status"] != "confirmed")):
        return None
    depart = datetime.fromisoformat(event["starts_utc"])
    arrive = datetime.fromisoformat(event["ends_utc"])
    if not 0 < (arrive - depart).total_seconds() <= 24 * 3600:
        return None
    actual = "actual" in event.get("times", {})
    if event.get("diverted_to") and not actual:
        return None
    origin = event["origin"]
    destination = event.get("diverted_to") or event["destination"]
    a, b = flighty.airport_point(origin), flighty.airport_point(destination)
    if not a or not b or a == b:
        return None
    departure = flighty.airport_clock(origin, event["starts_utc"])
    arrival = flighty.airport_clock(destination, event["ends_utc"])
    if not departure or not arrival:
        return None
    return {"provider": event["provider"], "event_id": event["id"], "flight_number": event["flight_number"],
            "origin": origin, "destination": destination, "diverted": bool(event.get("diverted_to")),
            "departure": departure, "arrival": arrival, "basis": "actual" if actual else "scheduled"}, depart, arrive, a, b


def _match(event, stops, starts, trip_id):
    route = endpoints(event)
    if not route:
        return None
    summary, depart, arrive, a, b = route
    pos = bisect_right(starts, depart)
    if not 0 < pos < len(stops):
        return None
    # Never jump over a conflicting stop to reach one with better coordinates.
    before, after = stops[pos-1], stops[pos]
    if (trip_id not in (before["trip_id"], after["trip_id"]) or not before["ended_utc"]
            or (pos > 1 and (starts[pos-2] == starts[pos-1] or before["prior_end"] > before["started_utc"]))
            or (pos + 1 < len(stops) and starts[pos] == starts[pos+1])):
        return None
    finish = datetime.fromisoformat(before["ended_utc"])
    if finish < starts[pos-1] or finish > depart or starts[pos] < arrive:
        return None
    left = _stop(before, trip_id, a, b, (depart - finish).total_seconds())
    right = _stop(after, trip_id, b, a, (starts[pos] - arrive).total_seconds())
    if not left or not right:
        return None
    return {**summary, "before": left, "after": right}


def connections(conn, trip_id, plans):
    """Within the trip or at one edge. Neither source can assign a stop to a trip."""
    flights = [e for e in plans if e["kind"] == "flight" and e["starts_utc"] and e["ends_utc"]
               and e["status"] != "tentative" and (e["provider"] != "msgvault" or e["status"] == "confirmed")]
    if not flights:
        return []
    stops = list(conn.execute("""
        SELECT v.id,v.started_utc,v.ended_utc,v.center_lat,v.center_lon,t.trip_id,
               COALESCE(MAX(v.ended_utc) OVER (ORDER BY v.started_utc,v.id
                   ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),'') AS prior_end
        FROM visits v LEFT JOIN trip_visits t ON t.visit_id=v.id
        WHERE v.started_utc IS NOT NULL ORDER BY v.started_utc,v.id"""))
    starts = [datetime.fromisoformat(s["started_utc"]) for s in stops]
    return [match for flight in flights if (match := _match(flight, stops, starts, trip_id))]
