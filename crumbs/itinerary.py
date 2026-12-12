"""Offline TripIt calendar import. Schedules are observations of plans only.

Keep the minimal normalized fields, never free-form descriptions, addresses,
attendees, account links, raw UIDs or confirmation codes. Only a recognized
lodging header is used as a name. Unknown summaries stay unnamed.
"""

from collections import Counter
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import re



_FLIGHT = re.compile(r"([A-Z0-9]{2,3}\s?\d{1,4}[A-Z]?) ([A-Z]{3}) TO ([A-Z]{3})")
_LODGING = re.compile(r"check-(in|out):\s*(.+)", re.I)


def _fields(summary):
    flight = _FLIGHT.fullmatch(summary.upper())
    if flight:
        number, origin, destination = flight.groups()
        return "flight", None, number.replace(" ", ""), origin, destination
    hotel = _LODGING.fullmatch(summary)
    if hotel:
        label = hotel[2].strip()
        if len(label) > 200 or re.search(r"@|://|#|\b(?:reservation|confirmation|booking|code)\b", label, re.I):
            label = None
        return "lodging_" + hotel[1].lower(), label, None, None, None
    for prefix, kind in (("pick-up", "car_pickup"), ("drop-off", "car_dropoff")):
        if summary.casefold().startswith(prefix):
            return kind, None, None, None, None
    return "event", None, None, None, None


def _utc(dt):
    if isinstance(dt, datetime) and dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat(" ", timespec="seconds")
    return None


def _time(event, field):
    dt = event.decoded(field)
    if isinstance(dt, datetime):
        if event[field].params.get("TZID") and dt.tzinfo is None:
            raise ValueError("Unknown time zone")
        instant = _utc(dt)
        return dt.isoformat(" ", timespec="seconds"), instant, "timed" if instant else "floating"
    if isinstance(dt, date):
        return dt.isoformat(), None, "date"
    raise ValueError("Unsupported calendar date")


def _parse(event):
    if event.errors or any(k in event for k in ("RRULE", "RDATE", "EXDATE", "RECURRENCE-ID", "DURATION")):
        raise ValueError("Unsupported calendar component")
    for field in ("UID", "DTSTART", "DTEND", "DTSTAMP", "SUMMARY", "GEO", "SEQUENCE", "STATUS", "LAST-MODIFIED"):
        if isinstance(event.get(field), list):
            raise ValueError("Multiple calendar fields")
    uid = str(event["UID"]).strip()
    if not uid or "@tripit." not in uid.lower():
        raise ValueError("Expected TripIt event UID")
    start, start_utc, mode = _time(event, "DTSTART")
    end = end_utc = None
    if "DTEND" in event:
        end, end_utc, end_mode = _time(event, "DTEND")
        if end_mode != mode or (end_utc or end) <= (start_utc or start):
            raise ValueError("Invalid event interval")
    revised = _utc(event.decoded("LAST-MODIFIED" if "LAST-MODIFIED" in event else "DTSTAMP"))
    seq = int(event.get("SEQUENCE", 0))
    if revised is None or seq < 0:
        raise ValueError("Missing version timestamp")
    lat = lon = None
    if "GEO" in event:
        point = event["GEO"]
        lat, lon = float(point.latitude), float(point.longitude)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Invalid calendar point")
        if lat == lon == 0:
            lat = lon = None
    kind, label, flight, origin, destination = _fields(str(event.get("SUMMARY", "")).strip())
    status = str(event.get("STATUS", "scheduled")).casefold()
    if status not in ("confirmed", "cancelled", "tentative", "scheduled"):
        raise ValueError("Unknown event status")
    return (sha256(uid.encode()).hexdigest(), seq, revised, kind, status, start, end, mode, start_utc,
            end_utc, label, flight, origin, destination, lat, lon)


def import_tripit(conn, path):
    """One transaction per local calendar. Replaying an older file cannot undo an edit."""
    from icalendar import Calendar

    data = Path(path).expanduser().read_bytes()
    digest = "sha256:" + sha256(data).hexdigest()
    try:
        calendar = Calendar.from_ical(data)
        if calendar.name != "VCALENDAR" or calendar.errors:
            raise ValueError
        items = calendar.walk("VEVENT")
        if not items:
            raise ValueError
    except Exception:
        raise ValueError("Expected a TripIt calendar containing events") from None
    rows = []
    for i, item in enumerate(items, 1):
        try:
            rows.append(_parse(item))
        except Exception:
            # Parser errors can include complete fields, URLs or reservation details.
            raise ValueError(f"Invalid or unsupported TripIt event {i}. Check UID, times and recurrence.") from None
    added = changed = older = 0
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        source = conn.execute("SELECT id FROM source_imports WHERE kind='tripit' AND source_ref=?", (digest,)).fetchone()
        source_id = source[0] if source else conn.execute(
            "INSERT INTO source_imports(kind,scope,source_ref) VALUES ('tripit','TripIt calendar',?)", (digest,)).lastrowid
        for row in rows:
            previous = conn.execute(
                """SELECT event_key,sequence,revised_utc,kind,status,starts_at,ends_at,time_kind,starts_utc,ends_utc,
                          name,flight_number,origin,destination,lat,lon
                   FROM itinerary_latest WHERE provider='tripit' AND event_key=?""", (row[0],)).fetchone()
            if previous:
                previous = tuple(previous)
                if row == previous:
                    continue
                if row[1:3] == previous[1:3]:
                    raise ValueError("TripIt supplied conflicting data with the same event version")
                if row[1:3] < previous[1:3]:
                    older += 1
                    continue
                changed += 1
            else:
                added += 1
            conn.execute(
                """INSERT INTO itinerary_observations(provider,event_key,sequence,revised_utc,kind,status,
                       starts_at,ends_at,time_kind,starts_utc,ends_utc,name,flight_number,origin,destination,lat,lon,import_id)
                   VALUES ('tripit',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (*row, source_id))
    return {"events": len(rows), "added": added, "revised": changed, "older": older,
            "kinds": dict(Counter(r[3] for r in rows)), "date_only": sum(r[7] == "date" for r in rows)}


def events(conn):
    """Plan details for an owner. Suppress local file metadata and exact positions."""
    from . import flighty

    plans = [dict(r) for r in conn.execute(
        """SELECT id,provider,kind,status,starts_at,ends_at,time_kind,starts_utc,ends_utc,
                  name,flight_number,origin,destination FROM itinerary_events
           ORDER BY COALESCE(starts_utc,starts_at),id""")]
    return sorted(plans + flighty.events(conn), key=lambda e: (e["starts_utc"] or e["starts_at"], e["provider"], e["id"]))


def overlaps(event, trip):
    """Conservative time overlap with a photo trip. Never move trip boundaries."""
    if event.get("time_kind") == "airport" and not (event["starts_utc"] and event["ends_utc"]):
        return False
    if event["starts_utc"]:
        a, b = trip["started_utc"], trip["ended_utc"]
        start, end = event["starts_utc"], event["ends_utc"]
    else:
        a, b = trip["started_at"], trip["ended_at"]
        start, end = event["starts_at"], event["ends_at"]
        if event["time_kind"] == "date" and a and b:
            a, b = a[:10], b[:10]
    return bool(a and b and start <= b and (a < end if end else a <= start))


def lodging_spans(conn):
    """Pair adjacent check-in/out markers only when identity and dates agree.

    Resolve a UTC hotel event's local night using the event coordinates. A
    missing zone leaves it unpaired. Do not use a marker's one-hour duration
    as a booked interval.
    """
    from collections import defaultdict
    from zoneinfo import ZoneInfo
    from . import names, places, tz

    by_name = defaultdict(list)
    for event in conn.execute(
            """SELECT * FROM itinerary_events WHERE kind IN ('lodging_in','lodging_out')
               AND name IS NOT NULL AND lat IS NOT NULL AND lon IS NOT NULL"""):
        key = names.normalize(event["name"])
        if not key:
            continue
        if event["starts_utc"]:
            zone = tz.zone_at(event["lat"], event["lon"])
            if not zone:
                continue
            day = datetime.fromisoformat(event["starts_utc"]).replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone)).date()
        else:
            day = date.fromisoformat(event["starts_at"][:10])
        by_name[key].append((day, event))
    pairs = []
    for markers in by_name.values():
        markers.sort(key=lambda r: (r[0], r[1]["starts_at"], r[1]["id"]))
        for (arrival, first), (departure, last) in zip(markers, markers[1:]):
            if first["kind"] != "lodging_in" or last["kind"] != "lodging_out":
                continue
            if not 0 < (departure - arrival).days <= 60:
                continue
            if places.haversine_m(first["lat"], first["lon"], last["lat"], last["lon"]) > 150:
                continue
            pairs.append({"name": first["name"], "arrival": arrival.isoformat(), "departure": departure.isoformat(),
                          "events": [first["id"], last["id"]], "lat": first["lat"], "lon": first["lon"]})
    return pairs
