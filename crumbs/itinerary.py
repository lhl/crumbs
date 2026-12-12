"""Offline iCalendar import. Schedules are observations of plans only.

Keep the minimal normalized fields, never free-form descriptions, addresses,
attendees, account links or raw UIDs. Use different source keys and rules
for TripIt schedules and ordinary calendar events.
"""

from collections import Counter
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import re

from . import runs

_FLIGHT = re.compile(r"([A-Z0-9]{2,3}\s?\d{1,4}[A-Z]?) ([A-Z]{3}) TO ([A-Z]{3})")
_LODGING = re.compile(r"check-(in|out):\s*(.+)", re.I)
_RECURRENCE = ("RRULE", "RDATE", "EXDATE", "EXRULE", "RECURRENCE-ID")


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


def _title(event):
    summary = str(event.get("SUMMARY", "")).strip()
    if (not summary or len(summary) > 160 or not summary.isprintable()
            or str(event.get("CLASS", "PUBLIC")).upper() != "PUBLIC"
            or re.search(r"@|://|www\.|[0-9]{6}|\b(?:booking|confirmation|password|passcode|secret|pin)\b", summary, re.I)):
        return None
    return summary


def _parse(event, tripit, method):
    if event.errors or "DURATION" in event or any(k in event for k in _RECURRENCE):
        raise ValueError("Unsupported calendar component")
    for field in ("UID", "DTSTART", "DTEND", "DTSTAMP", "SUMMARY", "GEO", "SEQUENCE", "STATUS", "LAST-MODIFIED"):
        if isinstance(event.get(field), list):
            raise ValueError("Multiple calendar fields")
    uid = str(event["UID"]).strip()
    if not uid or ("@tripit." in uid.lower()) != tripit:
        raise ValueError("Unexpected event UID")
    status = str(event.get("STATUS", "scheduled")).casefold()
    if status not in ("confirmed", "cancelled", "tentative", "scheduled"):
        raise ValueError("Unknown event status")
    if method == "CANCEL":
        status = "cancelled"
    if status == "cancelled" and "DTSTART" not in event and "DTEND" not in event:
        # A cancellation can identify its event by UID alone. No clock is invented.
        start, start_utc, mode = "", None, "unknown"
    else:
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
    if tripit and "GEO" in event:
        point = event["GEO"]
        lat, lon = float(point.latitude), float(point.longitude)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Invalid calendar point")
        if lat == lon == 0:
            lat = lon = None
    if tripit:
        kind, label, flight, origin, destination = _fields(str(event.get("SUMMARY", "")).strip())
    else:
        kind, label, flight, origin, destination = "event", _title(event), None, None, None
    return (sha256(uid.encode()).hexdigest(), seq, revised, kind, status, start, end, mode, start_utc,
            end_utc, label, flight, origin, destination, lat, lon)


def import_tripit(conn, path):
    return import_bytes(conn, Path(path).expanduser().read_bytes(), tripit=True)


def import_calendar(conn, path):
    return import_bytes(conn, Path(path).expanduser().read_bytes())


def import_bytes(conn, data, *, tripit=False):
    """One transaction per local calendar. Replaying an older file cannot undo an edit."""
    from icalendar import Calendar

    provider, title = ("tripit", "TripIt") if tripit else ("calendar", "iCalendar")
    digest = "sha256:" + sha256(data).hexdigest()
    try:
        calendar = Calendar.from_ical(data)
        if calendar.name != "VCALENDAR" or calendar.errors:
            raise ValueError
        items = calendar.walk("VEVENT")
        method = str(calendar.get("METHOD", "")).upper()
        if not items or method not in ("", "PUBLISH", "REQUEST", "CANCEL"):
            raise ValueError
    except Exception:
        raise ValueError(f"Expected an event calendar for {title}") from None
    # Never import a detached exception as a new event. Recurring series need
    # occurrence-level identity and expansion, including time zone transitions.
    series = {str(e.get("UID", "")).strip() for e in items if any(k in e for k in _RECURRENCE)}
    rows = []
    for i, item in enumerate(items, 1):
        try:
            uid = str(item.get("UID", "")).strip()
            if provider == "calendar" and uid in series and uid and "@tripit." not in uid.lower():
                continue
            rows.append(_parse(item, provider == "tripit", method))
        except Exception:
            # Parser errors can include complete fields, URLs or reservation details.
            raise ValueError(f"Invalid or unsupported {title} event {i}. Check source, UID, times and recurrence.") from None
    if not rows:
        raise ValueError("No single events to import. Recurring series are unsupported.")
    added = changed = older = 0
    with runs.atomic(conn) as conn:
        source = conn.execute("SELECT id FROM source_imports WHERE kind=? AND source_ref=?", (provider, digest)).fetchone()
        source_id = source[0] if source else conn.execute(
            "INSERT INTO source_imports(kind,scope,source_ref) VALUES (?,?,?)", (provider, title, digest)).lastrowid
        for row in rows:
            previous = conn.execute(
                """SELECT event_key,sequence,revised_utc,kind,status,starts_at,ends_at,time_kind,starts_utc,ends_utc,
                          name,flight_number,origin,destination,lat,lon
                   FROM itinerary_latest WHERE provider=? AND event_key=?""", (provider, row[0])).fetchone()
            if previous:
                previous = tuple(previous)
                if row == previous:
                    continue
                if row[1:3] == previous[1:3]:
                    raise ValueError(f"{title} supplied conflicting data with the same event version")
                if row[1:3] < previous[1:3]:
                    older += 1
                    continue
                changed += 1
            else:
                added += 1
            insert_plan(conn, provider, row, source_id)
    result = {"events": len(rows), "added": added, "revised": changed, "older": older,
              "kinds": dict(Counter(r[3] for r in rows)), "date_only": sum(r[7] == "date" for r in rows)}
    if provider == "calendar":
        result["skipped_recurring"] = len(items) - len(rows)
    return result


def insert_plan(conn, provider, row, source_id):
    return conn.execute(
        """INSERT INTO itinerary_observations(provider,event_key,sequence,revised_utc,kind,status,
               starts_at,ends_at,time_kind,starts_utc,ends_utc,name,flight_number,origin,destination,lat,lon,import_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (provider, *row, source_id)).lastrowid


def events(conn):
    """Plan details for an owner. Suppress local file metadata and exact positions."""
    from . import flighty

    plans = [dict(r) for r in conn.execute(
        """SELECT id,provider,kind,status,starts_at,ends_at,time_kind,starts_utc,ends_utc,
                  name,flight_number,origin,destination FROM itinerary_events
           ORDER BY COALESCE(starts_utc,starts_at),id""")]
    if any(p["kind"] == "train" for p in plans):
        numbers = dict(conn.execute("SELECT plan_id,train_number FROM mail_references WHERE train_number IS NOT NULL"))
        for plan in plans:
            if plan["kind"] == "train":
                plan["train_number"] = numbers.get(plan["id"])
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
            """SELECT * FROM itinerary_events WHERE provider='tripit' AND kind IN ('lodging_in','lodging_out')
               AND name IS NOT NULL AND lat IS NOT NULL AND lon IS NOT NULL"""):
        key = names.normalize(event["name"])
        if not key:
            continue
        if event["starts_utc"]:
            zone = tz.zone_at(event["lat"], event["lon"])
            if not zone:
                continue
            try:
                day = datetime.fromisoformat(event["starts_utc"]).replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone)).date()
            except OverflowError:
                continue
        else:
            day = date.fromisoformat(event["starts_at"][:10])
        by_name[key].append((day, event))
    pairs = []
    for markers in by_name.values():
        markers.sort(key=lambda r: (r[0], r[1]["starts_at"], r[1]["id"]))
        for (arrival, first), (departure, last) in zip(markers, markers[1:]):
            if first["kind"] != "lodging_in" or last["kind"] != "lodging_out":
                continue
            # A tentative marker still breaks adjacency. Skipping it earlier
            # could link the wrong pair of dates at a frequently visited hotel.
            if "tentative" in (first["status"], last["status"]):
                continue
            if not 0 < (departure - arrival).days <= 60:
                continue
            if places.haversine_m(first["lat"], first["lon"], last["lat"], last["lon"]) > 150:
                continue
            pairs.append({"name": first["name"], "provider": "tripit",
                          "arrival": arrival.isoformat(), "departure": departure.isoformat(),
                          "events": [first["id"], last["id"]], "lat": first["lat"], "lon": first["lon"]})
    return pairs


def lodging_reservations(conn):
    """Confirmed email plans with property names and explicit stay dates. No implied location."""
    from . import names

    bookings = []
    for row in conn.execute("""
            SELECT id,name,starts_at,ends_at,starts_utc,ends_utc,time_kind
            FROM itinerary_events WHERE provider='msgvault' AND status='confirmed'
            AND kind='lodging' AND name IS NOT NULL AND ends_at IS NOT NULL ORDER BY id"""):
        arrival, departure = row["starts_at"][:10], row["ends_at"][:10]
        if not 0 < (date.fromisoformat(departure) - date.fromisoformat(arrival)).days <= 60:
            continue
        core = names.core(row["name"])
        if not names.distinctive(core) or core in {"hotel", "motel", "hostel", "resort", "ホテル", "旅館"}:
            continue
        bookings.append(dict(row) | {"provider": "msgvault", "events": [row["id"]],
                                     "arrival": arrival, "departure": departure})
    return bookings
