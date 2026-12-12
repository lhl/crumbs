"""Compare current plans to current Foursquare observations without inferring attendance."""
from datetime import datetime, timedelta

from . import flight_links, geo, itinerary, lodging, names


AIRPORT_RADIUS_M = 3000
HOURS = 6
LIMIT = 3


def _nearby(conn, start, end, point, radius):
    # Use the checked_utc range index for each short window.
    for row in conn.execute("""
            SELECT id,venue_name AS name,category,checked_utc,offset_min,lat,lon,
                   datetime(checked_utc,printf('%+d minutes',offset_min)) AS displayed
            FROM checkins WHERE +provider='foursquare' AND checked_utc BETWEEN ? AND ?
            AND lat IS NOT NULL AND lon IS NOT NULL AND (lat<>0 OR lon<>0)""", (str(start), str(end))):
        distance = geo.haversine_m(row["lat"], row["lon"], *point)
        if distance <= radius:
            yield row, distance


def _observed(row, distance):
    return {"id": row["id"], "name": row["name"], "category": row["category"],
            "time": row["displayed"] or row["checked_utc"], "checked_utc": row["checked_utc"],
            "offset_min": row["offset_min"] if row["displayed"] else None, "distance_m": round(distance)}


def _airport(conn, anchor, point, opposite, before):
    delta = timedelta(hours=HOURS)
    start = max(anchor, datetime.min + delta) - delta if before else anchor
    end = anchor if before else min(anchor, datetime.max - delta) + delta
    matches = []
    for row, distance in _nearby(conn, start, end, point, AIRPORT_RADIUS_M):
        if distance >= geo.haversine_m(row["lat"], row["lon"], *opposite):
            continue
        gap = abs((datetime.fromisoformat(row["checked_utc"]) - anchor).total_seconds())
        matches.append({**_observed(row, distance), "gap_seconds": int(gap)})
    matches.sort(key=lambda m: (m["gap_seconds"], m["distance_m"], m["id"]))
    return {"total": len(matches), "items": matches[:LIMIT]}


def _flight(conn, event):
    route = flight_links.endpoints(event)
    if not route:
        return None
    info, depart, arrive, a, b = route
    return {**info, "hours": HOURS, "radius_m": AIRPORT_RADIUS_M,
            "before": _airport(conn, depart, a, b, True), "after": _airport(conn, arrive, b, a, False)}


def _property(conn, pair):
    arrival, departure = pair["arrival"], pair["departure"]
    # Include a day of UTC padding on each side. The check-in's own offset
    # determines its local date, including on the day of checkout.
    day = timedelta(days=1)
    start = max(datetime.fromisoformat(arrival), datetime.min + day) - day
    end = min(datetime.fromisoformat(departure), datetime.max - 2 * day) + 2 * day
    point = pair["lat"], pair["lon"]
    label = names.normalize(pair["name"])
    matches = []
    for row, distance in _nearby(conn, start, end, point, lodging.RADIUS_M):
        if (row["offset_min"] is None or not row["displayed"]
                or not arrival <= row["displayed"][:10] <= departure
                or (row["category"] or "").casefold() not in lodging.CATEGORIES):
            continue
        name = names.normalize(row["name"])
        matches.append((distance, {**_observed(row, distance), "names_agree": name == label if name else None}))
    matches.sort(key=lambda m: (m[0], m[1]["checked_utc"], m[1]["id"]))
    return {"arrival": arrival, "departure": departure, "events": pair["events"], "radius_m": lodging.RADIUS_M,
            "total": len(matches), "name_matches": sum(m["names_agree"] is True for _, m in matches),
            "items": [m for _, m in matches[:LIMIT]]}


def read(conn, provider=None, event_id=None):
    """A specific plan for the owner viewer, or all events for the local CLI."""
    conn.execute("SAVEPOINT plan_checkins")
    try:
        plans = itinerary.events(conn)
        if provider is not None:
            plans = [e for e in plans if e["provider"] == provider and e["id"] == event_id]
            if not plans:
                raise LookupError("Plan no longer available. Refresh History.")
        markers = {}
        for event in plans:
            if event["kind"] == "flight":
                event["nearby_checkins"] = _flight(conn, event)
            elif event["provider"] == "tripit" and event["kind"] in ("lodging_in", "lodging_out"):
                event["nearby_checkins"] = None
                markers[event["id"]] = event
        if markers:
            for pair in itinerary.lodging_spans(conn):
                selected = markers.keys() & pair["events"]
                if selected:
                    comparison = _property(conn, pair)
                    for key in selected:
                        markers[key]["nearby_checkins"] = comparison
        return plans[0] if provider is not None else plans
    finally:
        conn.execute("RELEASE plan_checkins")
