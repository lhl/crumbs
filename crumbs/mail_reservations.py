"""Read bounded Schema.org reservation fields from selected HTML mail, offline."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
import json
import re
import unicodedata

from .itinerary import _utc


KINDS = {
    "EventReservation": "ticket",
    "FlightReservation": "flight",
    "FoodEstablishmentReservation": "restaurant",
    "LodgingReservation": "lodging",
    "TrainReservation": "train",
}
SCHEMA = {"https://schema.org", "http://schema.org"}
MAX_BYTES = 4 * 1024 * 1024


def _term(value):
    if not isinstance(value, str):
        return None
    for url in SCHEMA:
        if value.startswith(url + "/"):
            return value[len(url)+1:]
    return value


def _text(value):
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFKC", value).strip()
    if (not text or len(text) > 120 or not text.isprintable()
            or re.search(r"@|://|www\.|[<>#]|[0-9]{6}|\b(?:booking|reservation|confirmation|code|pin|password|secret)\b",
                         text, re.I)):
        return None
    return text


def _time(value):
    if not isinstance(value, str):
        raise ValueError
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return date.fromisoformat(value).isoformat(), None, "date"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
                        r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:?[0-5][0-9])?", value):
        raise ValueError
    dt = datetime.fromisoformat(value)
    offset = dt.utcoffset()
    if offset is not None and abs(offset) > timedelta(hours=14):
        raise ValueError
    if value.endswith(("-00:00", "-0000")):
        dt = dt.replace(tzinfo=None)
    return dt.isoformat(" ", timespec="seconds"), _utc(dt), "timed" if dt.tzinfo else "floating"


def _iata(data, size):
    code = data.get("iataCode") if isinstance(data, dict) else None
    if isinstance(code, str) and re.fullmatch("[A-Za-z]{3}" if size == 3 else "[A-Za-z0-9]{2}", code):
        return code.upper()
    raise ValueError


def _flight(data):
    origin = _iata(data.get("departureAirport"), 3)
    destination = _iata(data.get("arrivalAirport"), 3)
    airline = data.get("airline") or data.get("provider")
    flight = str(data.get("flightNumber") or "").replace(" ", "").upper()
    if re.fullmatch(r"[0-9]{1,4}[A-Z]?", flight):
        flight = _iata(airline, 2) + flight
    if not re.fullmatch(r"[A-Z0-9]{2,3}[0-9]{1,4}[A-Z]?", flight) or flight.isdigit() or origin == destination:
        raise ValueError
    return flight, origin, destination


@dataclass(frozen=True)
class Reservation:
    kind: str
    status: str
    start: str
    end: str | None
    precision: str
    start_utc: str | None
    end_utc: str | None
    name: str | None
    flight: str | None
    origin: str | None
    destination: str | None
    reference: str | None = field(repr=False)
    train: tuple[str, str, str | None] | None = None

    def fields(self):
        return (self.kind, self.status, self.start, self.end, self.precision, self.start_utc,
                self.end_utc, self.name, self.flight, self.origin, self.destination)


def _reservation(item, kind):
    value = item.get("reservationStatus")
    if isinstance(value, dict):
        value = value.get("@id", "")
    status = _term(value)
    states = {"Confirmed": "confirmed", "Pending": "tentative", "Hold": "tentative",
              "Cancelled": "cancelled", "Canceled": "cancelled"}
    if value is not None and (not status or status.removeprefix("Reservation") not in states):
        raise ValueError
    state = states[status.removeprefix("Reservation")] if status else "scheduled"
    reference = item.get("reservationId") or item.get("reservationNumber")
    if not isinstance(reference, (int, str)) or isinstance(reference, bool):
        reference = None
    ref = str(reference).strip() if reference else ""
    if len(ref) > 160 or not ref.isprintable():
        raise ValueError
    resource = item.get("reservationFor")
    if not isinstance(resource, dict):
        raise ValueError
    name = flight = origin = destination = train = None
    if kind in ("flight", "train"):
        begin, finish = resource.get("departureTime"), resource.get("arrivalTime")
        if kind == "flight":
            flight, origin, destination = _flight(resource)
        else:
            stops = []
            for attr in ("departureStation", "arrivalStation"):
                station = resource.get(attr)
                if not isinstance(station, dict) or not (label := _text(station.get("name"))):
                    raise ValueError
                stops.append(label)
            name = " → ".join(stops)
            number = str(resource.get("trainNumber") or "").strip().upper()
            if (not re.fullmatch(r"(?:[A-Z]{1,8}[ -]?)?[0-9]{1,5}[A-Z]?", number)
                    or number.replace(" ", "") == ref.upper().replace(" ", "")):
                number = None
            train = (stops[0], stops[1], number)
    else:
        name = _text(resource.get("name"))
        if kind == "lodging":
            begin = item.get("checkinTime", item.get("checkinDate"))
            finish = item.get("checkoutTime", item.get("checkoutDate"))
            if not finish:
                raise ValueError
        elif kind == "restaurant":
            begin, finish = item.get("startTime"), item.get("endTime")
        else:
            begin, finish = resource.get("startDate"), resource.get("endDate")
    if name and ref and len(ref) >= 4 and ref.casefold() in name.casefold():
        name = train = None
    start, start_utc, precision = _time(begin)
    end = end_utc = None
    if finish is not None:
        end, end_utc, mode = _time(finish)
        if mode != precision or (end_utc or end) <= (start_utc or start):
            raise ValueError
    return Reservation(kind, state, start, end, precision, start_utc, end_utc,
                       name, flight, origin, destination, ref or None, train)


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.reading = False
        self.quoted = 0
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        if tag == "blockquote":
            self.quoted += 1
        if tag == "script" and not self.quoted:
            mime = dict(attrs).get("type") or ""
            self.reading = mime.partition(";")[0].strip().lower() == "application/ld+json"
            if self.reading:
                if len(self.blocks) >= 64:
                    raise ValueError
                self.blocks.append("")

    def handle_data(self, data):
        if self.reading:
            self.blocks[-1] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.reading = False
        elif tag == "blockquote":
            self.quoted = max(0, self.quoted - 1)


def _items(node, context=None):
    if isinstance(node, list):
        for child in node:
            yield from _items(child, context)
    elif isinstance(node, dict):
        value = node.get("@context", context)
        if not isinstance(value, str) or value.rstrip("/") not in SCHEMA:
            return
        if "@graph" in node:
            yield from _items(node["@graph"], value)
        if kind := KINDS.get(_term(node.get("@type")) or ""):
            yield _reservation(node, kind)


def read(raw: bytes) -> list[Reservation]:
    """Only a primary HTML body is eligible. Never follow URLs, read attachments or evaluate scripts."""
    if len(raw) > MAX_BYTES:
        raise ValueError("Oversized message")
    try:
        message = BytesParser(policy=policy.default).parsebytes(raw)
        body = message.get_body(preferencelist=("html",))
        if body is None or body.is_attachment():
            return []
        scripts = _Scripts()
        scripts.feed(body.get_content())
        scripts.close()
        reservations = []
        for block in scripts.blocks:
            for reservation in _items(json.loads(block)):
                if len(reservations) >= 128:
                    raise ValueError
                reservations.append(reservation)
        return reservations
    except Exception:
        # MIME headers, character-set errors and JSON decoding details can be private.
        raise ValueError("Unreadable structured reservation") from None
