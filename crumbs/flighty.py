"""Read an owner's Flighty CSV locally. Preserve airport clocks as observations.

The export has no per-flight revision clock. The current version is the last
distinct observation first seen by Crumbs. Neither schedules nor operating
times prove that the owner boarded a flight.
"""

import csv
from datetime import date, datetime, timezone
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
import io
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import runs

CLOCKS = {"gate_out": "Gate Departure", "takeoff": "Take off", "landing": "Landing", "gate_in": "Gate Arrival"}
REQUIRED = {"Airline", "Flight", "From", "To", "Canceled"}


def _hash(fields):
    return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _record(row):
    if None in row or None in row.values():
        raise ValueError("column count")

    def get(name):
        return row.get(name, "").strip()

    origin, dest, diversion = (get(k).upper() for k in ("From", "To", "Diverted To"))
    for airport in (origin, dest, diversion or dest):
        if not re.fullmatch("[A-Z]{3}", airport):
            raise ValueError("airport")
    airline, number = get("Airline").upper(), get("Flight").upper()
    if airline and not re.fullmatch("[A-Z0-9]{2,3}", airline):
        raise ValueError("airline")
    if number and not re.fullmatch("[0-9]{1,5}[A-Z]?", number):
        raise ValueError("flight number")
    cancelled = {"true": 1, "false": 0, "": None}[get("Canceled").casefold()]
    clocks = {}
    for field, title in CLOCKS.items():
        for mode in ("Scheduled", "Actual"):
            value = get(f"{title} ({mode})")
            if not value:
                continue
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2})?", value):
                raise ValueError("airport clock")
            datetime.fromisoformat(value)
            clocks.setdefault(mode.lower(), {})[field] = value
    day = get("Date") or next((clocks[m][k][:10] for m in ("scheduled", "actual")
                              for k in ("gate_out", "takeoff") if k in clocks.get(m, {})), "")
    day = date.fromisoformat(day).isoformat()
    uid = get("Flight Flighty ID")
    if not uid and not (airline and number):
        raise ValueError("no flight identity")
    key = _hash(["id", uid] if uid else ["route", day, airline, number, origin, dest])
    fields = (day, (airline + number) or None, origin, dest, diversion or None, cancelled,
              json.dumps(clocks, sort_keys=True))
    return key, _hash(fields), *fields


def import_flighty(conn, path):
    return import_bytes(conn, Path(path).expanduser().read_bytes())


def import_bytes(conn, data):
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        columns = reader.fieldnames or []
        if (not REQUIRED.issubset(columns) or len(columns) != len(set(columns))
                or not {"Date", "Gate Departure (Scheduled)", "Gate Departure (Actual)",
                        "Take off (Scheduled)", "Take off (Actual)"}.intersection(columns)):
            raise ValueError
        rows = {}
        for i, raw in enumerate(reader, 1):
            try:
                row = _record(raw)
                if row[0] in rows and rows[row[0]] != row:
                    raise ValueError
                rows[row[0]] = row
            except (ValueError, KeyError, TypeError):
                raise ValueError(f"Invalid or conflicting Flighty record {i}") from None
        if not rows:
            raise ValueError
    except (UnicodeError, csv.Error):
        raise ValueError("Expected a UTF-8 Flighty CSV") from None
    except ValueError as e:
        raise ValueError(str(e) or "Expected a Flighty CSV with flight records") from None

    added = changed = 0
    digest = "sha256:" + sha256(data).hexdigest()
    with runs.atomic(conn) as conn:
        source = conn.execute("SELECT id FROM source_imports WHERE kind='flighty' AND source_ref=?", (digest,)).fetchone()
        source_id = source[0] if source else conn.execute(
            "INSERT INTO source_imports(kind,scope,source_ref) VALUES ('flighty','Flighty CSV',?)", (digest,)).lastrowid
        for row in rows.values():
            prior = conn.execute("SELECT 1 FROM flight_observations WHERE event_key=? LIMIT 1", (row[0],)).fetchone()
            inserted = conn.execute(
                """INSERT INTO flight_observations(event_key,version_hash,departure_day,flight_number,origin,
                   destination,diverted_to,cancelled,clocks_json,import_id) VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(event_key,version_hash) DO NOTHING""", (*row, source_id)).rowcount
            if prior:
                changed += inserted
            else:
                added += inserted
    return {"flights": len(rows), "new": added, "revised": changed,
            "cancelled": sum(row[7] == 1 for row in rows.values())}


@lru_cache(maxsize=1)
def _airports():
    import airportsdata

    return airportsdata.load("IATA")


def departure_day(origin, starts_utc):
    """Resolve a calendar instant at its departure airport, or leave the day unknown."""
    local = airport_clock(origin, starts_utc)
    return local[:10] if local else None


def airport_clock(code, stamp):
    zone = _airports().get(code, {}).get("tz")
    if not zone:
        return None
    try:
        instant = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)
        return instant.astimezone(ZoneInfo(zone)).isoformat(" ", timespec="minutes")
    except (ValueError, ZoneInfoNotFoundError, OverflowError):
        return None


def airport_point(code):
    row = _airports().get(code)
    return (row["lat"], row["lon"]) if row and row["lat"] is not None and row["lon"] is not None else None


def _clock(text, airport, basis, date_only):
    if not text:
        return None
    zone_name = _airports().get(airport, {}).get("tz")
    value = {"local": text, "airport": airport, "basis": basis, "zone": zone_name, "utc": None}
    if not zone_name or date_only:
        return value
    try:
        zone = ZoneInfo(zone_name)
    except (ValueError, ZoneInfoNotFoundError):
        return value
    local = datetime.fromisoformat(text)
    # Resolve only unique instants. A daylight-saving gap or fold is not one.
    times = {local.replace(tzinfo=zone, fold=i).astimezone(timezone.utc) for i in (0, 1)}
    valid = [t for t in times if t.astimezone(zone).replace(tzinfo=None) == local]
    if len(valid) == 1:
        value["utc"] = valid[0].replace(tzinfo=None).isoformat(" ")
    return value


def _event(r, zone_source):
    raw = json.loads(r["clocks_json"])
    times = {}
    for mode, values in raw.items():
        destination = (r["diverted_to"] or r["destination"]) if mode == "actual" else r["destination"]
        dep = "gate_out" if values.get("gate_out") else "takeoff"
        arr = "gate_in" if values.get("gate_in") else "landing"
        only_dates = all(v[11:] in ("00:00", "00:00:00") for v in values.values())
        times[mode] = {"departure": _clock(values.get(dep), r["origin"], dep, only_dates),
                       "arrival": _clock(values.get(arr), destination, arr, only_dates), "date_only": only_dates}
    # Do not splice an actual departure into a scheduled arrival window.
    chosen = times.get("actual") or times.get("scheduled") or {}
    departure, arrival = chosen.get("departure") or {}, chosen.get("arrival") or {}
    start, end = departure.get("utc"), arrival.get("utc")
    if start and end and end <= start:
        start = end = None
    return {"id": r["id"], "provider": "flighty", "kind": "flight", "flight_number": r["flight_number"],
            "departure_day": r["departure_day"],
            "origin": r["origin"], "destination": r["destination"], "diverted_to": r["diverted_to"],
            "status": "diverted" if r["diverted_to"] else "actual times" if "actual" in times else "scheduled",
            "time_kind": "airport", "times": times, "zone_source": zone_source,
            "starts_at": departure.get("local", r["departure_day"]).replace("T", " "),
            "ends_at": arrival["local"].replace("T", " ") if arrival else None,
            "starts_utc": start, "ends_utc": end}


def events(conn):
    rows = list(conn.execute("SELECT * FROM flights WHERE cancelled IS NOT 1"))
    if not rows:
        return []
    zone_source = "airportsdata " + version("airportsdata")
    return [_event(r, zone_source) for r in rows]
