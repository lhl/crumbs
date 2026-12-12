"""Explain overnight stops from existing sources, without inferring a hotel from proximity."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import home, itinerary, places


RADIUS_M = 150
CATEGORIES = ("hotel", "resort", "hostel", "motel", "inn", "lodge", "bed and breakfast", "ryokan", "vacation rental")


def _is_away(homes, day, lat, lon):
    h = homes.at(day)
    return h and places.haversine_m(h["center_lat"], h["center_lon"], lat, lon) > home.AWAY_KM * 1000


def _overnights(stay):
    """One local 03:00 per night. Skip nonexistent clocks and unknown zones."""
    if not stay["zone"] or not stay["started_local"] or not stay["ended_local"]:
        return
    try:
        zone = ZoneInfo(stay["zone"])
    except (ValueError, ZoneInfoNotFoundError):
        return
    start = datetime.fromisoformat(stay["started_local"])
    end = datetime.fromisoformat(stay["ended_local"])
    three = start.replace(hour=3, minute=0, second=0, microsecond=0)
    if three < start:
        three += timedelta(days=1)
    while three <= end:
        stamp = three.replace(tzinfo=zone).astimezone(timezone.utc)
        if stamp.astimezone(zone).replace(tzinfo=None) == three:
            yield (three.date() - timedelta(days=1)).isoformat(), stamp.replace(tzinfo=None)
        three += timedelta(days=1)


def _trip(trips, instant):
    matches = [trip for trip in trips if trip["started_utc"] <= instant <= trip["ended_utc"]]
    return matches[0] if len(matches) == 1 else None


def _hotel_checkins(conn):
    categories = ",".join("?" for _ in CATEGORIES)
    return [dict(r) for r in conn.execute(
        f"""SELECT id,provider,checked_utc,offset_min,venue_name AS name,lat,lon FROM checkins
            WHERE lower(category) IN ({categories}) AND venue_name IS NOT NULL AND lat IS NOT NULL AND lon IS NOT NULL
            ORDER BY checked_utc""", CATEGORIES)]


def _photos(conn, start, end):
    return [dict(r) for r in conn.execute(
        """SELECT m.id AS media_id,m.gps_lat AS lat,m.gps_lon AS lon,m.captured_local,c.model,
                  t.utc,vm.visit_id FROM current_classification c JOIN media_items m ON m.id=c.media_id
           JOIN current_media_time t ON t.media_id=m.id LEFT JOIN visit_media vm ON vm.media_id=m.id
           WHERE m.gps_lat IS NOT NULL AND m.gps_lon IS NOT NULL AND t.utc BETWEEN ? AND ?
           AND EXISTS (SELECT 1 FROM json_each(c.labels_json,'$.evidence_types') WHERE value='lodging')""",
        (start, end))]


def _nearby(items, lat, lon, *fields):
    for r in items:
        distance = places.haversine_m(lat, lon, r["lat"], r["lon"])
        if distance <= RADIUS_M:
            yield {**{key: r[key] for key in fields}, "distance_m": round(distance)}


def evidence(conn, trip_id=None):
    """Owner-only read. Require a home baseline and keep alternatives separate.

    Check-ins and hotel photos may predate a dwell. Look from the preceding
    afternoon to the following morning. The relationship remains inferred.
    """
    trips = list(conn.execute("SELECT * FROM trips WHERE started_utc IS NOT NULL AND ended_utc IS NOT NULL"))
    homes = home.HomeIndex(list(conn.execute("SELECT * FROM home_periods")))
    if not homes.periods:
        return {"nights": [], "other_checkins": [], "has_home": False}
    checkins = _hotel_checkins(conn)
    scheduled = itinerary.lodging_spans(conn)
    linked = set()
    candidates = []
    for stay in conn.execute("SELECT * FROM stays WHERE overnight=1 ORDER BY started_at"):
        for night, stamp in _overnights(stay):
            lat, lon = stay["center_lat"], stay["center_lon"]
            if not _is_away(homes, night, lat, lon):
                continue
            trip = _trip(trips, stamp.isoformat(" "))
            if trip_id is not None and (not trip or trip["id"] != trip_id):
                continue
            start = (stamp - timedelta(hours=12)).isoformat(" ")
            end = (stamp + timedelta(hours=6)).isoformat(" ")
            candidates.append((stay, night, trip, start, end))
    photos = _photos(conn, min(r[3] for r in candidates), max(r[4] for r in candidates)) if candidates else []
    nights = []
    for stay, night, trip, start, end in candidates:
        lat, lon = stay["center_lat"], stay["center_lon"]
        observed = list(_nearby((r for r in checkins if start <= r["checked_utc"] <= end), lat, lon,
                                "id", "provider", "name", "checked_utc"))
        linked.update(r["id"] for r in observed)
        related = list(_nearby((r for r in photos if start <= r["utc"] <= end), lat, lon,
                               "media_id", "visit_id", "model", "captured_local"))
        plans = list(_nearby((r for r in scheduled if r["arrival"] <= night < r["departure"]), lat, lon,
                             "name", "arrival", "departure", "events"))
        pois = [p for p in places.places_within(conn, lat, lon, RADIUS_M) if p["sector"] == "lodging"]
        nights.append({"night": night, "stay_id": stay["id"], "zone": stay["zone"],
                       "started_local": stay["started_local"], "ended_local": stay["ended_local"],
                       "points": stay["point_count"], "trip_id": trip["id"] if trip else None,
                       "trip": trip["name"] if trip else None, "checkins": observed, "photos": related,
                       "plans": plans, "nearby_count": len(pois),
                       "nearby": [{k: p[k] for k in ("id", "name", "source", "distance_m")} for p in pois[:3]]})
    others = []
    for r in checkins:
        trip = _trip(trips, r["checked_utc"])
        if not trip or (trip_id is not None and trip_id != trip["id"]) or r["id"] in linked:
            continue
        local = datetime.fromisoformat(r["checked_utc"]) + timedelta(minutes=r["offset_min"] or 0)
        if _is_away(homes, local.date().isoformat(), r["lat"], r["lon"]):
            others.append({"id": r["id"], "name": r["name"], "checked_utc": r["checked_utc"],
                           "provider": r["provider"], "trip_id": trip["id"], "trip": trip["name"]})
    return {"nights": nights, "other_checkins": others, "has_home": True}
