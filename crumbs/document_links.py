"""Compare inferred document fields to current records within one read snapshot.

Candidates only. Neither a shared itinerary nor an exact business name proves
identity, purchase or attendance. Never join on the photo's own timestamp.
"""

from datetime import datetime
from functools import cached_property

from . import flighty, itinerary, names


def _flights(conn, data):
    if not all(data[k] for k in ("service", "origin", "destination")):
        return
    route = (data["service"].replace(" ", ""), data["origin"], data["destination"])
    for row in conn.execute("""
        SELECT id FROM flights WHERE cancelled IS NOT 1
        AND flight_number=? AND origin=? AND destination=? AND departure_day=? ORDER BY id""", (*route, data["date"])):
        yield {"provider": "flighty", "events": [row["id"]], "basis": "flight-route-day"}
    for row in conn.execute("""
        SELECT id,provider,starts_at,starts_utc FROM itinerary_events WHERE kind='flight'
        AND (provider='tripit' OR (provider='msgvault' AND status='confirmed'))
        AND flight_number=? AND origin=? AND destination=? ORDER BY id""", route):
        day = (flighty.departure_day(data["origin"], row["starts_utc"]) if row["starts_utc"]
               else row["starts_at"][:10])
        if day == data["date"]:
            yield {"provider": row["provider"], "events": [row["id"]], "basis": "flight-route-day"}


def _receipts(conn, data, business):
    day = data["date"]
    printed = datetime.fromisoformat(f"{day} {data['time']}")
    # Bounds include all supported offsets. The provider must supply that offset.
    rows = conn.execute("""
        SELECT id,venue_name,datetime(checked_utc,offset_min||' minutes') AS local_time
        FROM checkins WHERE provider='foursquare' AND offset_min IS NOT NULL
        AND checked_utc>=date(?,'-1 day') AND checked_utc<date(?,'+2 days') ORDER BY id""", (day, day))
    for row in rows:
        local = row["local_time"]
        if not local or local[:10] != day or names.normalize(row["venue_name"]) != business:
            continue
        gap = abs((datetime.fromisoformat(local) - printed).total_seconds())
        if gap <= 3600:
            yield {"provider": "foursquare", "events": [row["id"]], "basis": "merchant-day-time",
                   "gap_seconds": int(gap)}


def _trains(conn, data):
    route = names.normalize(data["origin"]), names.normalize(data["destination"])
    if not all(route) or route[0] == route[1]:
        return
    for row in conn.execute("""
            SELECT p.id,p.starts_at,r.departure_station,r.arrival_station,r.train_number
            FROM itinerary_events p JOIN mail_references r ON r.plan_id=p.id
            WHERE p.kind='train' AND p.provider='msgvault' AND p.status='confirmed'
              AND substr(p.starts_at,1,10)=? ORDER BY p.id""", (data["date"],)):
        if (names.normalize(row["departure_station"]), names.normalize(row["arrival_station"])) != route:
            continue
        number = row["train_number"]
        minute = row["starts_at"][11:16]
        service = bool(data["service"] and number)
        time = bool(data["time"] and minute)
        if service and data["service"].replace(" ", "") != number.replace(" ", ""):
            continue
        if time and data["time"] != minute:
            continue
        if service or time:
            yield {"provider": "msgvault", "events": [row["id"]],
                   "basis": "train-route-service" if service else "train-route-time"}


class Candidates:
    """Reuse lodging pairs for a page of documents. Discard after each read."""

    def __init__(self, conn):
        self.conn = conn

    @cached_property
    def stays(self):
        return itinerary.lodging_spans(self.conn)

    @cached_property
    def reservations(self):
        return itinerary.lodging_reservations(self.conn)

    def links(self, data):
        if not data["date"]:
            return []
        if data["kind"] == "boarding_pass":
            return list(_flights(self.conn, data))
        if data["kind"] == "train_ticket":
            return list(_trains(self.conn, data))
        business = names.normalize(data["business"])
        core = names.core(business)
        if not names.distinctive(core) or core in {"hotel", "motel", "hostel", "resort", "ホテル", "旅館"}:
            return []
        if data["kind"] == "lodging_confirmation" and data["checkout"]:
            return [{"provider": s["provider"], "events": s["events"], "basis": "property-dates"}
                    for s in self.stays + self.reservations if names.normalize(s["name"]) == business
                    and s["arrival"] == data["date"] and s["departure"] == data["checkout"]]
        if data["kind"] == "receipt" and data["time"]:
            return list(_receipts(self.conn, data, business))
        return []

    @cached_property
    def plans(self):
        return {(p["provider"], p["id"]): p for p in itinerary.events(self.conn)}

    def details(self, link):
        """Show the source clocks and names so an owner can inspect the comparison."""
        records = []
        for eid in link["events"]:
            if link["provider"] == "foursquare":
                event = self.conn.execute("""
                    SELECT venue_name AS name,datetime(checked_utc,offset_min||' minutes') AS starts_at
                    FROM checkins WHERE id=?""", (eid,)).fetchone()
                records.append(dict(event))
            else:
                plan = self.plans[link["provider"], eid]
                name = (f"{plan['flight_number']} · {plan['origin']} → {plan['destination']}"
                        if plan["kind"] == "flight" else plan["name"])
                record = {"name": name, "starts_at": plan["starts_at"]}
                if plan.get("train_number"):
                    record["name"] = f"{plan['train_number']} · {name}"
                if plan["kind"] == "lodging":
                    record["ends_at"] = plan["ends_at"]
                records.append(record)
        return {**link, "records": records}
