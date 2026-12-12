"""Explain overnight stops from existing sources, without inferring a hotel from proximity."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import areas, geo, home, itinerary, names, places, plan_reviews
from .timeutil import overnight_instants, utc_naive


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
    start = utc_naive(stay["started_at"]).astimezone(zone)
    end = utc_naive(stay["ended_at"]).astimezone(zone)
    yield from overnight_instants(start, end)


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


def _bookings(reservations, night, stamp, observed):
    """An email has no GPS. Require a uniquely matching nearby hotel check-in."""
    if not observed:
        return
    for plan in reservations:
        if not plan["arrival"] <= night < plan["departure"]:
            continue
        if plan["starts_utc"] and not plan["starts_utc"] <= stamp.isoformat(" ") < plan["ends_utc"]:
            continue
        if plan["time_kind"] == "floating":
            local = (datetime.fromisoformat(night) + timedelta(days=1, hours=3)).isoformat(" ")
            if not plan["starts_at"] <= local < plan["ends_at"]:
                continue
        label = names.normalize(plan["name"])
        matches = [r for r in observed if r["provider"] == "foursquare" and names.normalize(r["name"]) == label]
        if len(matches) == 1:
            yield {"provider": plan["provider"], "events": plan["events"], "name": plan["name"],
                   "arrival": plan["arrival"], "departure": plan["departure"], "checkin_id": matches[0]["id"]}


class StaleNight(Exception):
    """An older tab, changed dwell or missing home baseline makes the answer unsafe."""


def _nights(conn, homes):
    for stay in conn.execute("SELECT * FROM stays WHERE overnight=1 ORDER BY started_at"):
        for night, stamp in _overnights(stay):
            if _is_away(homes, night, stay["center_lat"], stay["center_lon"]):
                # Neither the trip nor a replaceable GPS stay ID identifies a night.
                anchor = [night, stamp.isoformat(), stay["zone"], stay["started_at"], stay["ended_at"],
                          stay["center_lat"], stay["center_lon"]]
                key = sha256(json.dumps(anchor, separators=(",", ":")).encode()).hexdigest()
                yield key, night, stamp, stay


def _answer(conn, key):
    row = conn.execute("SELECT id AS revision,decision,name FROM current_lodging_reviews WHERE night_key=?",
                       (key,)).fetchone()
    return {"key": key, "revision": 0, "decision": None, "name": None, **(dict(row) if row else {})}


def trip_nights(conn):
    """Raw away-dwell observations for segmentation, independent of lodging decisions."""
    homes = home.active_index(conn)
    trips = list(conn.execute("SELECT * FROM trips WHERE started_utc IS NOT NULL AND ended_utc IS NOT NULL"))
    for key, night, stamp, stay in _nights(conn, homes):
        instant = stamp.isoformat(" ")
        if trip := _trip(trips, instant):
            yield trip["id"], key, night, instant, stay


def review(conn, key, revision, decision, name=None):
    """Confirm only what the owner supplied. A suggested property is never preselected."""
    if (type(revision) is not int or revision < 0 or decision not in ("stay", "dismiss", "clear")
            or (name is not None and (not isinstance(name, str) or len(name) > 250 or not name.isprintable()))):
        raise ValueError("Invalid overnight answer or name.")
    name = (name or "").strip() or None
    if name and decision != "stay":
        raise ValueError("A name requires a confirmed stay.")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        homes = home.active_index(conn)
        matches = [day for k, day, _, _ in _nights(conn, homes) if k == key]
        if len(matches) != 1 or _answer(conn, key)["revision"] != revision:
            raise StaleNight
        conn.execute("INSERT INTO lodging_reviews(night_key,night,decision,name) VALUES (?,?,?,?)",
                     (key, matches[0], decision, name))
        return _answer(conn, key)


def evidence(conn, trip_id=None, *, area=None, night_date=None):
    conn.execute("SAVEPOINT lodging_read")
    try:
        return _evidence(conn, trip_id, area, night_date)
    finally:
        conn.execute("RELEASE lodging_read")


def _near(lat, lon):
    hit = geo.locate(lat, lon)
    if hit and hit["distance_m"] <= 40000:
        return (hit["city"] if hit["distance_m"] <= 15000 else hit["region"]) or hit["country"]
    return None


def _scheduled(pairs, reservations, nights):
    """One property interval per source. Adjacent stays are not overlapping.

    A matching GPS night can lend context. It never turns a booking into
    proof of attendance, even when the owner reviewed that GPS night.
    """
    linked = defaultdict(set)
    for night in nights:
        for p in night["plans"]:
            linked[tuple(p["events"])].add(night["night"])
    plans = pairs + reservations
    starts = sorted(p["arrival"] for p in plans)
    ends = sorted(p["departure"] for p in plans)
    result = []
    for p in plans:
        arrival, departure = p["arrival"], p["departure"]
        count = (date.fromisoformat(departure) - date.fromisoformat(arrival)).days
        overlaps = bisect_left(starts, departure) - bisect_right(ends, arrival) - 1
        result.append({"name": p["name"], "provider": p["provider"], "events": p["events"],
                       "arrival": arrival, "departure": departure, "nights": count, "overlaps": overlaps,
                       "near": _near(p["lat"], p["lon"]) if p["provider"] == "tripit" else None,
                       "gps_dates": sorted(linked[tuple(p["events"])])})
    return sorted(result, key=lambda p: (p["arrival"], p["departure"], p["events"][0]), reverse=True)


def overview(conn, *, plan_area=None):
    """Owner overview including plans that predate any track or home baseline."""
    conn.execute("SAVEPOINT lodging_overview")
    try:
        scheduled = itinerary.lodging_spans(conn)
        reservations = itinerary.lodging_reservations(conn)
        report = _evidence(conn, None, None, None, scheduled=scheduled, reservations=reservations)
        plans, detached = plan_reviews.project(conn, _scheduled(scheduled, reservations, report["nights"]))
        if plan_area:
            # Never assign an email a position based on a similar hotel name.
            matches = areas.match_centers(((p["events"][0], p["lat"], p["lon"]) for p in scheduled), plan_area)
            plans = [p for p in plans if p["provider"] == "tripit" and p["events"][0] in matches]
        dates = {date.fromisoformat(p["arrival"]) + timedelta(days=i)
                 for p in plans for i in range(p["nights"])}
        return {**report, "scheduled": plans, "planned_dates": len(dates), "detached_plans": detached}
    finally:
        conn.execute("RELEASE lodging_overview")


def for_question(conn, trip_id, area):
    """Keep reviewed plans separate from possible clues in overnight answers."""
    conn.execute("SAVEPOINT stay_question")
    try:
        if not conn.execute("SELECT 1 FROM current_plan_stay_reviews WHERE decision!='clear' LIMIT 1").fetchone():
            return _evidence(conn, trip_id, area, None), []
        plans, _ = plan_reviews.project(conn, itinerary.lodging_spans(conn) + itinerary.lodging_reservations(conn))
        pending = [p for p in plans if p["review"]["decision"] is None]
        confirmed = [p for p in plans if p["review"]["decision"] == "stay"]
        if area and confirmed:
            matches = areas.match_centers(((p["events"][0], p["lat"], p["lon"]) for p in confirmed
                                           if p["provider"] == "tripit"), area)
            confirmed = [p for p in confirmed if p["provider"] == "tripit" and p["events"][0] in matches]
        report = _evidence(conn, trip_id, area, None,
                           scheduled=[p for p in pending if p["provider"] == "tripit"],
                           reservations=[p for p in pending if p["provider"] == "msgvault"])
        return report, confirmed
    finally:
        conn.execute("RELEASE stay_question")


def _evidence(conn, trip_id, area, night_date, *, scheduled=None, reservations=None):
    """Owner-only read. Require a home baseline and keep alternatives separate.

    Check-ins and hotel photos may predate a dwell. Look from the preceding
    afternoon to the following morning. The relationship remains inferred.
    """
    from . import trip_names

    trips = [dict(r) for r in conn.execute("SELECT * FROM trips WHERE started_utc IS NOT NULL AND ended_utc IS NOT NULL")]
    titles = trip_names.titles(conn, trip_id)
    for trip in trips:
        if title := titles.get(trip["id"]):
            trip["name"] = title["name"]
    homes = home.active_index(conn)
    if not homes.periods:
        return {"nights": [], "other_checkins": [], "has_home": False}
    linked = set()
    candidates = []
    away = list(_nights(conn, homes))
    if area:
        matches = areas.match_centers(
            ((key, s["center_lat"], s["center_lon"]) for key, _, _, s in away), area)
        away = [item for item in away if item[0] in matches]
    for key, night, stamp, stay in away:
        if night_date and night != night_date:
            continue
        trip = _trip(trips, stamp.isoformat(" "))
        if trip_id is not None and (not trip or trip["id"] != trip_id):
            continue
        start = (stamp - timedelta(hours=12)).isoformat(" ")
        end = (stamp + timedelta(hours=6)).isoformat(" ")
        candidates.append((stay, night, trip, start, end, key, stamp))
    if night_date and not candidates:
        return {"nights": [], "other_checkins": [], "has_home": True}
    checkins = _hotel_checkins(conn)
    if scheduled is None:
        scheduled = itinerary.lodging_spans(conn)
    if reservations is None:
        reservations = itinerary.lodging_reservations(conn)
    photos = _photos(conn, min(r[3] for r in candidates), max(r[4] for r in candidates)) if candidates else []
    nights = []
    for stay, night, trip, start, end, key, stamp in candidates:
        lat, lon = stay["center_lat"], stay["center_lon"]
        observed = list(_nearby((r for r in checkins if start <= r["checked_utc"] <= end), lat, lon,
                                "id", "provider", "name", "checked_utc"))
        linked.update(r["id"] for r in observed)
        related = list(_nearby((r for r in photos if start <= r["utc"] <= end), lat, lon,
                               "media_id", "visit_id", "model", "captured_local"))
        plans = list(_nearby((r for r in scheduled if r["arrival"] <= night < r["departure"]), lat, lon,
                             "provider", "name", "arrival", "departure", "events"))
        plans.extend(_bookings(reservations, night, stamp, observed))
        pois = places.places_within(conn, lat, lon, RADIUS_M, sectors=("lodging",))
        near = _near(lat, lon)
        nights.append({"night": night, "stay_id": stay["id"], "zone": stay["zone"], "review": _answer(conn, key),
                       "near": near,
                       "started_local": stay["started_local"], "ended_local": stay["ended_local"],
                       "points": stay["point_count"], "trip_id": trip["id"] if trip else None,
                       "trip": trip["name"] if trip else None, "checkins": observed, "photos": related,
                       "plans": plans, "nearby_count": len(pois),
                       "nearby": [{k: p[k] for k in ("id", "name", "source", "distance_m")} for p in pois[:3]]})
    others = []
    if area or night_date:
        return {"nights": nights, "other_checkins": [], "has_home": True}
    for r in checkins:
        trip = _trip(trips, r["checked_utc"])
        if not trip or (trip_id is not None and trip_id != trip["id"]) or r["id"] in linked:
            continue
        local = datetime.fromisoformat(r["checked_utc"]) + timedelta(minutes=r["offset_min"] or 0)
        if _is_away(homes, local.date().isoformat(), r["lat"], r["lon"]):
            others.append({"id": r["id"], "name": r["name"], "checked_utc": r["checked_utc"],
                           "provider": r["provider"], "trip_id": trip["id"], "trip": trip["name"]})
    return {"nights": nights, "other_checkins": others, "has_home": True}
