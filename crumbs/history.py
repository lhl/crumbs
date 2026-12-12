"""Owner history grouped by camera-local days, trips and candidate places.

The index honors exactly the same owner decisions and abstentions as Ask.
Only registry ids and observed venue identities link visits to the same place.
Free-form answers group by label and are explicitly marked as such.
"""

from datetime import date
from hashlib import sha256
import json

from . import ask, descriptions, events, flight_links, itinerary, lodging, moments, names, places, review, segments
from . import checkin_overlaps, extract, signage, stop_boundaries
from . import trip_days, trip_names, venue_history

PAGE_SIZE = 16


def _identity(place, row):
    if not place["name"]:
        return None, None
    if row["venue_id"] and (place["status"] == "candidate-checkin" or
                            row["confirmed_checkin"] == row["checkin_id"]):
        if row["linked_place"] is not None and place["place_id"] in (None, row["linked_place"]):
            return f"p{row['linked_place']}", "shared venue ID"
        identity = f"{row['provider']}:{row['venue_id']}"
        return "v" + sha256(identity.encode()).hexdigest()[:24], "check-in venue"
    if place["place_id"] is not None:
        return f"p{place['place_id']}", "registry"
    return "n" + sha256(place["name"].casefold().encode()).hexdigest()[:24], "same label"


def _stops(conn, titles, kind="", value=None, on=None):
    where = {"trip": "t.id", "visit": "v.id", "day": "COALESCE(v.local_date,substr(v.started_at,1,10))"}.get(kind)
    sql = """SELECT v.id,v.started_at,v.ended_at,v.photo_count,v.local_date,t.id AS trip_id,t.name AS trip,
                    c.provider,c.venue_id,c.id AS checkin_id,pl.place_id AS linked_place,p.name AS linked_name,
                    CASE WHEN json_extract(u.reasons_json,'$.confirmed_checkin')
                         THEN json_extract(u.reasons_json,'$.checkin_id') END AS confirmed_checkin,
                    (SELECT min(media_id) FROM visit_media WHERE visit_id=v.id) AS cover
             FROM visits v LEFT JOIN trip_visits tv ON tv.visit_id=v.id
             LEFT JOIN trips t ON t.id=tv.trip_id
             LEFT JOIN current_visit_checkins l ON l.visit_id=v.id LEFT JOIN checkin_observations c ON c.id=l.checkin_id
             LEFT JOIN current_place_links pl ON pl.provider=c.provider AND pl.venue_id=c.venue_id AND pl.state='linked'
             LEFT JOIN places p ON p.id=pl.place_id
             LEFT JOIN visit_resolutions u ON u.visit_id=v.id AND u.created_by='user'"""
    if kind == "segment":
        sql += " WHERE v.id IN (SELECT visit_id FROM segment_visits WHERE segment_id=?)"
    elif where:
        sql += f" WHERE {where}=?"
    args = (value,) if where or kind == "segment" else ()
    if on:
        sql += " AND COALESCE(v.local_date,substr(v.started_at,1,10))=?"
        args = (*args, on)
    sql += " ORDER BY COALESCE(v.started_utc,v.started_at),v.id"
    for row in conn.execute(sql, args):
        place = ask.visit_place(conn, row["id"])
        key, basis = _identity(place, row)
        if kind == "place" and key != value:
            continue
        yield {"visit_id": row["id"], "start": row["started_at"], "end": row["ended_at"],
               "date": row["local_date"] or (row["started_at"] or "")[:10] or None,
               "trip_id": row["trip_id"], "trip": titles.get(row["trip_id"], {}).get("name", row["trip"]),
               "place_key": key, "basis": basis,
               "directory_name": row["linked_name"] if basis == "shared venue ID" else None,
               "place": place, "photos": row["photo_count"], "cover": row["cover"]}


def index(conn):
    groups = {"days": {}, "trips": {}, "places": {}}
    unknown = 0
    titles = trip_names.titles(conn)
    for stop in _stops(conn, titles):
        p = stop["place"]
        unknown += not p["name"]
        for section, key, name in (("days", stop["date"], stop["date"]),
                                   ("trips", stop["trip_id"], stop["trip"] or "Unnamed trip"),
                                   ("places", stop["place_key"], p["name"])):
            if key is None:
                continue
            group = groups[section].setdefault(key, {"key": key, "title": name, "count": 0, "photos": 0,
                                                     "confirmed": 0, "first": stop["date"], "cover": stop["cover"]})
            if section == "places":
                if group.get("basis") != "shared venue ID":
                    group["basis"] = stop["basis"]
                for alias in (name, stop["directory_name"]):
                    if alias and alias != group["title"] and alias not in group.setdefault("aliases", []):
                        group["aliases"].append(alias)
            group["last"] = stop["date"]
            group["count"] += 1
            group["photos"] += stop["photos"]
            group["confirmed"] += p["status"] == "confirmed"
    result: dict = {name: sorted(items.values(), key=lambda g: g["last"] or "", reverse=True)
              for name, items in groups.items()}
    result["places"].sort(key=lambda g: -g["count"])
    boundaries = dict(conn.execute("SELECT id,boundary_source FROM trips"))
    for trip in result["trips"]:
        trip["boundary_source"] = boundaries[trip["key"]]
        if title := titles.get(trip["key"]):
            trip["name_source"] = title["source"]
            trip["suggested"] = title["suggested"]
    result["detached_trip_names"] = trip_names.detached(conn, titles)
    result["unknown_places"] = unknown
    result["plans"] = itinerary.events(conn)
    return result


DIRECTORY_RADIUS_M = 150
_GENERIC_DESTINATIONS = {
    "museum", "gallery", "park", "shoppingmall", "mall", "airport", "terminal", "station",
    "公園", "博物館", "美術館", "空港", "空港駅", "ターミナル",
}


def directory_clues(conn, lat, lon, readings):
    """Show exact name correspondences at the camera, separate from the stop ranking."""
    if lat is None or lon is None:
        return []
    reads = {}
    for item in readings:
        read = item.get("name")
        core = names.core(read)
        if names.distinctive(core) and core not in _GENERIC_DESTINATIONS:
            reads.setdefault(names.normalize(read), read)
    if not reads:
        return []
    matches = {}
    for place in places.places_within(conn, lat, lon, DIRECTORY_RADIUS_M, sectors=("shop", "transport", "attraction")):
        for alias in names.place_names(place):
            key = names.normalize(alias)
            if key in reads:
                group = matches.setdefault(key, {"read": reads[key], "total": 0, "listings": []})
                group["total"] += 1
                if group["total"] <= 3:
                    group["listings"].append({field: place[field] for field in
                                              ("name", "kind", "source", "sector", "distance_m")})
                break  # One directory listing can have duplicate alternate names.
    return list(matches.values())


def _inspect(conn, vid, ex):
    """One stop only. Expose the inputs behind each inference, never raw model replies."""
    photos = []
    key = descriptions.active_key()
    for r in conn.execute(
            ask.VISIT_TIMES + """
               SELECT m.id,m.captured_local,m.gps_lat,m.gps_lon,t.offset_min,t.tz_source,
                      m.captured_precision AS precision,m.captured_at_source AS time_source,
                      c.model AS classifier,c.checkpoint AS triage,
                      c.created_by AS classification_method,c.run_id AS classification_run,
                      CASE WHEN cr.stage IN ('classify','classify-photos') THEN cr.stage END AS classification_stage,
                      c.recovered_prefix,
                      json_extract(c.labels_json,'$.confidence') AS classification_confidence,
                      json_extract(c.labels_json,'$.category') AS category,
                      e.model AS reader,e.checkpoint AS extraction,
                      e.created_by AS extraction_method,e.run_id AS extraction_run,
                      CASE WHEN r.stage IN ('extract','read-photos','reread-extractions') THEN r.stage END AS extraction_stage
               FROM visit_media vm JOIN media_items m ON m.id=vm.media_id
               LEFT JOIN visit_times t ON t.media_id=m.id
               LEFT JOIN current_classification c ON c.media_id=m.id
               LEFT JOIN runs cr ON cr.id=c.run_id
               LEFT JOIN current_extraction e ON e.media_id=m.id
               LEFT JOIN runs r ON r.id=e.run_id
               WHERE vm.visit_id=?1 ORDER BY coalesce(t.utc,t.local),m.id""", (vid,)):
        data = ex.get(r["id"]) or {}
        photo = dict(r)
        if photo.pop("recovered_prefix"):
            photo["classification_recovered"] = True
        if photo["classification_confidence"] not in ("high", "medium", "low"):
            del photo["classification_confidence"]
        if extract.uncertain_reading(data):
            photo["uncertain_reading"] = True
        readings = data.get("place_name_candidates") or []
        clues = directory_clues(conn, photo.pop("gps_lat"), photo.pop("gps_lon"), readings)
        photos.append({**photo, "text": data.get("visible_text"), "dishes": data.get("dish_candidates") or [],
                       "names": readings, "directory": clues, "description": descriptions.get(conn, r["id"], key)})
    stays = [dict(r) for r in conn.execute(
        "SELECT stay_id,center_distance_m,time_relation FROM visit_stays WHERE visit_id=? ORDER BY center_distance_m",
        (vid,))]
    score = conn.execute(
        """SELECT status,reasons_json,created_by FROM visit_resolutions
           WHERE visit_id=? AND created_by LIKE 'reconcile-%' ORDER BY id DESC LIMIT 1""", (vid,)).fetchone()
    reasons = json.loads(score["reasons_json"]) if score else {}
    ranking = reasons.get("ranked", []) if isinstance(reasons, dict) else []
    flags = signage.reading_flags(conn, vid)
    for candidate in ranking:
        if candidate["place_id"] in flags:
            candidate["reading_flags"] = flags[candidate["place_id"]]
        place = conn.execute("SELECT name,source FROM places WHERE id=?", (candidate["place_id"],)).fetchone()
        if place:
            candidate.update(dict(place))
    return {"photos": photos, "stays": stays, "ranking": ranking, "notes": reasons if isinstance(reasons, list) else [],
            "score_status": score["status"] if score else None,
            "scorer": score["created_by"] if score else None,
            "moments": [{k: m[k] for k in ("date", "start", "end", "offset_min", "media", "meal_hint")}
                        for m in moments.visit_moments(conn, vid, ex)]}


def read(conn, params):
    """Index, paged timeline or one detailed stop from a consistent snapshot."""
    kinds = [key for key in ("day", "trip", "segment", "place", "visit") if key in params]
    if len(kinds) > 1 or any(len(params[key]) != 1 for key in kinds):
        raise ValueError("Choose one day, trip, segment, place or visit")
    on = None
    if "on" in params:
        if kinds != ["trip"] or len(params["on"]) != 1:
            raise ValueError("Select one date within one trip")
        on = params["on"][0]
        if date.fromisoformat(on).isoformat() != on:
            raise ValueError("Expected YYYY-MM-DD")
    offset = int(params.get("offset", ["0"])[0])
    if offset < 0:
        raise ValueError("Expected a nonnegative offset")
    conn.execute("SAVEPOINT history_read")
    try:
        if not kinds:
            return index(conn)
        kind = kinds[0]
        value = params[kind][0]
        segment = None
        if kind == "segment":
            segment = conn.execute("SELECT * FROM current_trip_segments WHERE id=?", (value,)).fetchone()
            if segment is None:
                raise LookupError("No matching trip segment")
        titles = trip_names.titles(conn, value if kind == "trip" else None)
        stops = list(_stops(conn, titles, kind, value, on))
        daily = events.on_day(conn, value) if kind == "day" and not offset else None
        context = {}
        if kind == "trip":
            trip = conn.execute("SELECT * FROM trips WHERE id=?", (value,)).fetchone()
            if not trip:
                raise LookupError("No matching trip")
            context["trip_key"] = (titles.get(trip["id"]) or {}).get("key")
            if not offset:
                context.update(_trip_context(conn, trip, titles, stops, on))
        if not stops and segment is None and not (daily and any(daily.values())) and not context.get("trip_day"):
            raise LookupError("No matching visits")
        page = stops[offset:offset + PAGE_SIZE]
        ex = ask._latest_extractions(conn, [s["visit_id"] for s in page])
        for stop in page:
            vid = stop["visit_id"]
            card = ask.visit_card(conn, vid, ex=ex)
            if len(card["media"]) < 4:
                card["media"] = list(dict.fromkeys(card["media"] + ask._visit_media(conn, vid)))[:4]
            stop["card"] = card
            if kind == "visit":
                stop["stop_key"] = stop_boundaries.identity(conn, vid)
                visit = conn.execute("SELECT * FROM visits WHERE id=?", (vid,)).fetchone()
                stop["boundary_source"] = visit["boundary_source"]
                stop["evidence"] = _inspect(conn, vid, ex)
                stop["evidence"]["earlier_checkins"] = venue_history.clues(conn, visit)
                stop["evidence"]["other_checkins"] = checkin_overlaps.for_visit(
                    conn, vid, question_id=card["review"]["question_id"] if card["review"] else None)
                stop["place_review"] = review.stop_controls(conn, vid)
        out = {**context, "total": len(stops), "offset": offset, "stops": page,
               "next": offset + PAGE_SIZE if offset + PAGE_SIZE < len(stops) else None}
        if daily:
            out["events"] = daily
        if segment is not None and not offset:
            keys = {r[0] for r in conn.execute("SELECT night_key FROM segment_nights WHERE segment_id=?", (value,))}
            if keys:
                stay = lodging.evidence(conn, segment["trip_id"])
                out["lodging"] = {**stay, "other_checkins": [],
                                  "nights": [n for n in stay["nights"] if n["review"]["key"] in keys]}
        return out
    finally:
        conn.execute("RELEASE history_read")


def _trip_context(conn, trip, titles, stops, on):
    tid = trip["id"]
    observations = trip_days.checkins(conn, trip)
    stay = lodging.evidence(conn, tid, night_date=on)
    if on:
        checks = [r for r in observations if r["time"][:10] == on] if observations is not None else None
        if not stops and not checks and not stay["nights"]:
            raise LookupError("No records on this trip date")
        return {"trip_day": {"day": on, "checkins": checks}, "lodging": stay}
    by_night = dict(conn.execute("""SELECT night_key,segment_id FROM segment_nights n
        JOIN current_trip_segments s ON s.id=n.segment_id WHERE s.trip_id=?""", (tid,)))
    for night in stay["nights"]:
        night["segment_id"] = by_night.get(night["review"]["key"])
    plans = itinerary.events(conn)
    return {"trip_name": titles.get(tid), "boundary_source": trip["boundary_source"],
            **({"checkins_in_window": len(observations)} if observations is not None else {}),
            "trip_days": trip_days.outline(stops, observations, stay["nights"]),
            "plans": [event for event in plans if itinerary.overlaps(event, trip)],
            "flight_connections": flight_links.connections(conn, tid, plans),
            "lodging": stay, "segments": segments.outline(conn, tid)}
