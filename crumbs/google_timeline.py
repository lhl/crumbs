"""Read Google Timeline visit estimates without importing tracks or user profiles."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json
import re

from . import runs

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_COORD = r"([+-]?[0-9]{1,3}(?:\.[0-9]+)?)"
_POINT = re.compile(rf"(?:geo:)?{_COORD}°?\s*,\s*{_COORD}°?")
_INSTANT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                      r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:0[0-9]|1[0-3]):[0-5][0-9]|[+-]14:00)")


def _instant(value, offset=None):
    if not isinstance(value, str) or not _INSTANT.fullmatch(value):
        raise ValueError
    dt = datetime.fromisoformat(value)
    if offset is not None:
        if type(offset) is not int or abs(offset) > 14 * 60:
            raise ValueError
        delta = timedelta(minutes=offset)
        if dt.utcoffset() not in (delta, timedelta(0)):
            raise ValueError
        dt = dt.astimezone(timezone(delta))
    return dt


def _clock(segment, key):
    if "duration" in segment:
        duration = segment["duration"]
        millis = duration.get(key + "TimestampMs")
        instant = duration.get(key + "Timestamp")
        if millis is not None:
            if not re.fullmatch(r"-?[0-9]{1,15}", str(millis)):
                raise ValueError
            stamp = _EPOCH + timedelta(milliseconds=int(millis))
            if instant is not None and _instant(instant) != stamp:
                raise ValueError
            return stamp
        return _instant(instant)
    return _instant(segment[key + "Time"], segment.get(key + "TimeTimezoneUtcOffsetMinutes"))


def _point(loc):
    lat, lon = loc.get("latitudeE7"), loc.get("longitudeE7")
    if lat is not None or lon is not None:
        if type(lat) is not int or type(lon) is not int:
            raise ValueError
        lat, lon = lat / 1e7, lon / 1e7
    elif loc.get("placeLocation") is not None:
        raw = loc["placeLocation"]
        value = raw.get("latLng") if isinstance(raw, dict) else raw
        match = _POINT.fullmatch(value.strip()) if isinstance(value, str) else None
        if not match:
            raise ValueError
        lat, lon = map(float, match.groups())
    else:
        return None, None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError
    return (None, None) if lat == lon == 0 else (lat, lon)


def _visit(segment, layout, secret):
    if layout == "semantic":
        clocks = segment["placeVisit"]
        location = clocks["location"]
    else:
        clocks = segment
        location = segment["visit"]["topCandidate"]
    start, end = _clock(clocks, "start"), _clock(clocks, "end")
    if start >= end:
        raise ValueError
    zone = "provider-offset" if start.utcoffset() or clocks.get("startTimeTimezoneUtcOffsetMinutes") is not None else "UTC"
    lat, lon = _point(location)
    place_id = location.get("placeId") or location.get("placeID")
    place_key = None
    if place_id is not None:
        if not isinstance(place_id, str) or not 1 <= len(place_id.strip()) <= 512:
            raise ValueError
        place_key = hmac.digest(secret, b"timeline-place:" + place_id.strip().encode(), "sha256").hex()
    name = location.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 250 or not name.isprintable():
        name = None
    elif (re.search(r"HOME|WORK", str(location.get("semanticType", "")), re.I)
          or name.strip().casefold() in ("home", "work", str(location.get("address", "")).strip().casefold())):
        name = None
    else:
        name = name.strip()
    if lat is None and not (place_key or name):
        raise ValueError
    # Fixed precision keeps inclusive/exclusive comparisons ordered in SQLite.
    utc = [dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat(" ", timespec="microseconds")
           for dt in (start, end)]
    fields = (layout, start.isoformat(" "), end.isoformat(" "), *utc, zone, place_key, name, lat, lon)
    key = sha256(json.dumps(fields).encode()).hexdigest()
    return key, *fields


def _segments(raw):
    if isinstance(raw, list):
        return "array", raw, "visit"
    if isinstance(raw, dict):
        if "timelineObjects" in raw and "semanticSegments" not in raw:
            return "semantic", raw["timelineObjects"], "placeVisit"
        if "semanticSegments" in raw and "timelineObjects" not in raw:
            return "device", raw["semanticSegments"], "visit"
    raise ValueError


def import_bytes(conn, data):
    try:
        layout, items, kind = _segments(json.loads(data))
        if not isinstance(items, list):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError("Expected Google Timeline visit history JSON.") from None
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    rows = {}
    visits = 0
    for i, segment in enumerate(items, 1):
        if isinstance(segment, dict) and kind not in segment:
            continue  # activity segments, timeline paths and other non-visit records
        try:
            if not isinstance(segment, dict):
                raise ValueError
            row = _visit(segment, layout, secret)
            rows[row[0]] = row
            visits += 1
        except (KeyError, AttributeError, ValueError, TypeError, OverflowError):
            raise ValueError(f"Invalid Timeline visit at segment {i}. Check the time and location fields.") from None
    if not rows:
        raise ValueError("No supported Google Timeline visits. Raw tracks and profiles are not imported.")
    digest = "sha256:" + sha256("".join(sorted(rows)).encode()).hexdigest()
    with runs.atomic(conn) as batch:
        previous = batch.execute("SELECT id FROM source_imports WHERE kind='google-timeline' AND source_ref=?",
                                 (digest,)).fetchone()
        batch_id = previous[0] if previous else batch.execute(
            "INSERT INTO source_imports(kind,scope,source_ref) VALUES ('google-timeline','Timeline visits',?)",
            (digest,)).lastrowid
        added = batch.executemany("""INSERT INTO timeline_visits(
            import_id,observation_key,format,starts_at,ends_at,starts_utc,ends_utc,zone_source,place_key,name,lat,lon)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(observation_key) DO NOTHING""",
                                  ((batch_id, *r) for r in rows.values())).rowcount
    return {"format": layout, "read": visits, "new": added, "non_visits": len(items) - visits,
            "without_coordinates": sum(r[-1] is None for r in rows.values())}


def on_day(conn, day):
    """Omit private identifiers, coordinates and ancillary record data even in the owner UI."""
    return [dict(row) for row in conn.execute("""
        SELECT id,starts_at,ends_at,zone_source,name,format,provenance
        FROM timeline_visits WHERE substr(starts_at,1,10)=? ORDER BY starts_utc,id""", (day,))]
