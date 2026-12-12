"""Generated MIME messages and the relevant shape of a local msgvault v0.27 archive."""

from contextlib import closing, redirect_stderr, redirect_stdout
from email.message import EmailMessage
from email.policy import SMTP
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch
import zlib

from crumbs import cli, config, db, events, history, itinerary, lodging, mail_reservations as markup, msgvault
from crumbs.document_links import Candidates
from crumbs.sources import ledger, removal


def booking(kind="LodgingReservation", status="ReservationConfirmed", **fields):
    record = {"@context": "https://schema.org", "@type": kind,
              "reservationNumber": "omit-reference", "reservationStatus": "https://schema.org/" + status,
              "underName": {"name": "omit-traveller"}, "price": "omit-price",
              "modifyReservationUrl": "https://example.invalid/omit-link"}
    if kind == "LodgingReservation":
        record.update(reservationFor={"@type": "Hotel", "name": "Blue Kite Inn", "address": "omit-address"},
                      checkinTime="2025-03-01T15:00:00+09:00", checkoutTime="2025-03-02T11:00:00+09:00")
    return record | fields


def html(record):
    return '<script type="application/ld+json">' + json.dumps(record) + '</script>'


def mail(body, *, attachment=None):
    email = EmailMessage(policy=SMTP)
    email["Subject"] = "omit-subject"
    email.set_content("omit-plain")
    email.add_alternative("<html>" + body + "<p>omit-body</p></html>", subtype="html")
    if attachment:
        email.add_attachment(attachment, subtype="html", filename="omit-attachment")
    return bytes(email)


def vault(path):
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE archive_metadata(key TEXT PRIMARY KEY,value TEXT);
        INSERT INTO archive_metadata VALUES('archive_uid','omit-vault');
        CREATE TABLE participants(id INTEGER PRIMARY KEY,domain TEXT);
        INSERT INTO participants VALUES(1,'reservations.example.invalid'),(2,'other.reservations.example.invalid');
        CREATE TABLE messages(id INTEGER PRIMARY KEY,source_id INTEGER DEFAULT 1,sender_id INTEGER DEFAULT 1,
            message_type TEXT DEFAULT 'email',subject TEXT,sent_at TEXT,is_from_me INTEGER DEFAULT 0,
            draft_authored INTEGER DEFAULT 0,is_forwarded INTEGER DEFAULT 0,deleted_at TEXT,deleted_from_source_at TEXT);
        CREATE TABLE message_raw(message_id INTEGER PRIMARY KEY,raw_data BLOB,raw_format TEXT DEFAULT 'mime',
            compression TEXT DEFAULT 'zlib',encryption_version INTEGER DEFAULT 0);
    """)
    return c


def send(c, mid, body, stamp="2025-01-01 01:00:00+00:00", sender=1, subject="Omit-subject · Booking confirmed"):
    with c:
        c.execute("INSERT INTO messages(id,sender_id,subject,sent_at) VALUES (?,?,?,?)", (mid, sender, subject, stamp))
        c.execute("INSERT INTO message_raw(message_id,raw_data) VALUES (?,?)", (mid, zlib.compress(mail(body))))


class MarkupTests(TestCase):
    def test_supported_shapes_and_independent_clocks(self):
        room = booking()
        del room["checkinTime"], room["checkoutTime"]
        room.update(checkinDate="2025-03-01", checkoutDate="2025-03-02")
        flight = booking("FlightReservation", status="Confirmed", reservationFor={
            "airline": {"iataCode": "ZZ"}, "flightNumber": "103", "departureAirport": {"iataCode": "NRT"},
            "arrivalAirport": {"iataCode": "SFO"}, "departureTime": "2025-03-01T17:00+09:00",
            "arrivalTime": "2025-03-01T09:00-08:00"})
        rail = booking("TrainReservation", reservationFor={"departureStation": {"name": "First"},
                       "arrivalStation": {"name": "Second"}, "departureTime": "2025-03-01T11:00",
                       "arrivalTime": "2025-03-01T11:50"})
        meal = booking("FoodEstablishmentReservation", status="ReservationHold",
                       reservationFor={"name": "Test Cafe"}, startTime="2025-03-01T12:00-00:00")
        ticket = booking("EventReservation", reservationFor={"name": "Kite show", "startDate": "2025-03-02"})
        del ticket["reservationStatus"], ticket["@context"]
        bundle = {"@context": "http://schema.org/", "@graph": [ticket]}
        rows = markup.read(mail(html([room, flight, rail, meal]) + html(bundle)))
        self.assertEqual([r.kind for r in rows], ["lodging", "flight", "train", "restaurant", "ticket"])
        self.assertEqual([r.precision for r in rows], ["date", "timed", "floating", "floating", "date"])
        self.assertEqual((rows[1].flight, rows[1].origin, rows[1].destination), ("ZZ103", "NRT", "SFO"))
        self.assertEqual((rows[1].start_utc, rows[1].end_utc), ("2025-03-01 08:00:00", "2025-03-01 17:00:00"))
        self.assertEqual(rows[2].name, "First → Second")
        self.assertEqual(rows[3].status, "tentative")
        self.assertEqual(rows[4].status, "scheduled")
        self.assertNotIn("omit-", repr(rows))

    def test_ignore_unrelated_scripts_quoted_messages_and_attachments(self):
        body = ("<blockquote>" + html(booking()) + "</blockquote>" + html({"@type": "Thing"})
                + html(booking() | {"@context": "https://example.invalid"}) +
                "<script>" + json.dumps(booking()) + "</script>")
        self.assertEqual(markup.read(mail(body, attachment=html(booking()))), [])
        self.assertEqual(markup.read(b"Content-Type: text/plain\r\n\r\n" + html(booking()).encode()), [])
        for name in ("Code 123456", "https://example.invalid", "omit-reference Inn", "omit@example.invalid"):
            record, = markup.read(mail(html(booking(reservationFor={"name": name}))))
            self.assertIsNone(record.name)

    def test_invalid_version_fields_and_clocks(self):
        for r in (booking(status="Something"), booking(checkoutTime=None),
                  booking(checkoutTime="2025-03-01T03:00Z"), booking(checkoutTime="2025-03-02"),
                  booking(checkinTime="2025-03-01T00:00+23:30"), booking(reservationFor=[]),
                  booking("FlightReservation", reservationFor={"flightNumber": "omit"})):
            with self.assertRaisesRegex(ValueError, "Unreadable structured reservation"):
                markup.read(mail(html(r)))


class MailReaderTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.c = self.enterContext(closing(db.connect(self.root / "test.db")))
        db.init_schema(self.c)
        self.path = self.root / "omit.db"
        self.vault = self.enterContext(closing(vault(self.path)))
        self.rules = self.root / "omit-rules.json"
        self.rule = {"domain": "reservations.example.invalid", "subject": "booking CONFIRMED"}
        self.rules.write_text(json.dumps([self.rule, self.rule | {"subject": "confirmed"}]))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("network request")))
        self.enterContext(patch.object(config, "DB_PATH", self.root / "test.db"))

    def run_import(self, **kwargs):
        return msgvault.import_mail(self.c, self.path, self.rules, **kwargs)

    def test_document_agreement_is_limited_to_active_confirmed_plans(self):
        from test_document_links import fields

        flight = booking("FlightReservation", reservationFor={
            "airline": {"iataCode": "ZZ"}, "flightNumber": "011", "departureAirport": {"iataCode": "JFK"},
            "arrivalAirport": {"iataCode": "LHR"}, "departureTime": "2025-03-02T01:15Z",
            "arrivalTime": "2025-03-02T09:00Z"})
        send(self.vault, 1, html([booking(), flight]))
        self.run_import()
        pass_ = fields(kind="boarding_pass", origin="JFK", destination="LHR", service="ZZ 011", date_text="2025-03-01")
        hotel = fields(kind="lodging_confirmation", business="Blue-Kite Inn", date_text="2025-03-01",
                       checkout_text="2025-03-02")
        source = Candidates(self.c)
        self.assertEqual(source.links(pass_), [{"provider": "msgvault", "events": [2], "basis": "flight-route-day"}])
        self.assertEqual(source.links(pass_ | {"date": "2025-03-02"}), [])
        self.assertEqual(source.links(pass_ | {"service": "ZZ 11"}), [])
        link, = source.links(hotel)
        self.assertEqual(link, {"provider": "msgvault", "events": [1], "basis": "property-dates"})
        self.assertIn("2025-03-02", source.details(link)["records"][0]["ends_at"])
        self.assertEqual(source.links(hotel | {"checkout": "2025-03-03"}), [])
        send(self.vault, 2, html([booking(status="ReservationPending"), flight | {"reservationStatus": "Cancelled"}]),
             stamp="2025-02-01T00:00Z")
        self.run_import()
        self.assertEqual(Candidates(self.c).links(pass_), [])
        self.assertEqual(Candidates(self.c).links(hotel), [])

    def test_train_departure_minute_or_service_and_conflicting_fields(self):
        from test_document_links import fields

        trip = {"departureStation": {"name": "First"}, "arrivalStation": {"name": "Second"},
                "departureTime": "2025-03-01T12:05+09:00", "trainNumber": "EX 42"}
        send(self.vault, 1, html(booking("TrainReservation", reservationFor=trip)))
        self.run_import()
        source = Candidates(self.c)
        card = fields(kind="train_ticket", origin="FIRST", destination="Second", date_text="2025-03-01",
                      service="EX42", time="12:05")
        result, = source.links(card)
        self.assertEqual(result, {"provider": "msgvault", "events": [1], "basis": "train-route-service"})
        self.assertEqual(source.details(result)["records"][0]["name"], "EX 42 · First → Second")
        self.assertEqual(source.links(card | {"time": None}), [result])
        self.assertEqual(source.links(card | {"service": None})[0]["basis"], "train-route-time")
        for change in ({"service": "EX43"}, {"time": "12:06"}, {"origin": "Elsewhere"}, {"date": "2025-03-02"},
                       {"origin": "Second", "destination": "First"}, {"service": None, "time": None}):
            self.assertFalse(source.links(card | change), change)
        self.assertEqual(self.run_import()["train_backfills"], 0)
        with self.c:
            self.c.execute("UPDATE mail_references SET train_number=NULL,departure_station=NULL,arrival_station=NULL")
        self.assertFalse(source.links(card))
        self.assertEqual(self.run_import(dry_run=True)["train_backfills"], 1)
        self.assertFalse(source.links(card))
        self.assertEqual(self.run_import()["train_backfills"], 1)
        self.assertEqual(source.links(card), [result])
        send(self.vault, 2, html(booking("TrainReservation", reservationFor=trip | {"trainNumber": "EX45"})))
        with self.assertRaisesRegex(ValueError, "Conflicting train"):
            self.run_import()
        self.assertEqual(len(ledger.read(self.c)["items"]), 1)
        with self.vault:
            self.vault.execute("UPDATE messages SET deleted_at=1 WHERE id=2")
        send(self.vault, 3, html(booking("TrainReservation", status="Cancelled", reservationFor=trip)),
             stamp="2025-02-01T00:00:00Z")
        self.run_import()
        self.assertFalse(source.links(card))

    def test_train_service_field_omits_booking_reference(self):
        trip = {"departureStation": {"name": "First"}, "arrivalStation": {"name": "Second"},
                "departureTime": "2025-03-01T12:05", "trainNumber": "AB 123"}
        send(self.vault, 1, html(booking("TrainReservation", reservationNumber="AB123", reservationFor=trip)))
        self.run_import()
        plan, = itinerary.events(self.c)
        self.assertIsNone(plan["train_number"])
        self.assertNotIn("AB123", json.dumps(plan))

    def test_email_stay_needs_unique_nearby_named_hotel_checkin_and_local_overnight(self):
        from test_checkins import add, fixture
        from test_history import add_trip
        from test_lodging import add_night

        c = self.enterContext(closing(fixture()))
        add_trip(c)
        add_night(c)
        actual = {"name": "Check in Inn"}
        records = [booking(reservationFor=actual, checkinTime="2025-11-24", checkoutTime="2025-11-25"),
                   booking(reservationFor={"name": "Map Inn"}, checkinTime="2025-11-24", checkoutTime="2025-11-25"),
                   booking(reservationFor=actual, checkinTime="2025-11-24T10:00Z", checkoutTime="2025-11-25T01:00+10:00",
                           reservationNumber="other"),
                   booking(reservationFor=actual, checkinTime="2025-11-24T12:00", checkoutTime="2025-11-25T02:30",
                           reservationNumber="another")]
        send(self.vault, 1, html(records))
        msgvault.import_mail(c, self.path, self.rules)

        def matching():
            night, = lodging.evidence(c)["nights"]
            self.assertIsNone(night["review"]["decision"])
            return [p for p in night["plans"] if p["provider"] == "msgvault"]

        plan, = matching()
        self.assertEqual(plan["name"], "Check in Inn")
        self.assertIn("checkin_id", plan)
        self.assertNotIn("distance_m", plan)
        from crumbs import ask

        plans = ask.ask(c, "Hotel bookings at Map Inn on 2025-11-24")
        planned, = plans["scheduled"]
        self.assertEqual((planned["provider"], planned["name"]), ("msgvault", "Map Inn"))
        self.assertNotIn("omit-", str(plans))
        self.assertIsNone(planned["near"])
        self.assertEqual(ask.ask(c, "Hotel reservations at Map Inn in Kyoto")["scheduled"], [])
        add(c, "other", name="Check-in Inn", when="2025-11-24 12:40:00")
        c.execute("UPDATE checkin_observations SET category='Hotel'")
        self.assertEqual(matching(), [])
        c.execute("UPDATE checkin_observations SET category='Cafe'")
        self.assertEqual(matching(), [])

    def test_read_bodies_only_after_both_filters_preview_and_replay(self):
        v = self.vault
        send(v, 1, html(booking()))
        send(v, 2, html(booking()), sender=2)
        send(v, 3, html(booking()), subject="omit-other")
        for i, key in enumerate(["is_from_me", "draft_authored", "is_forwarded", "deleted_at",
                                 "deleted_from_source_at", "message_type"], start=4):
            send(v, i, html(booking()))
            v.execute(f"UPDATE messages SET {key}=1 WHERE id=?", (i,))
        v.commit()
        before = self.path.read_bytes()
        with patch.object(msgvault, "_mime", wraps=msgvault._mime) as raw:
            preview = self.run_import(dry_run=True)
        self.assertEqual(preview["new_versions"], 1)
        self.assertEqual(preview["by_rule"], [1, 0])
        self.assertEqual([call.args[1] for call in raw.call_args_list], [1])
        self.assertEqual(ledger.read(self.c)["items"], [])
        buf = StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli.main(["import-msgvault", str(self.path), str(self.rules)]), 0)
        self.assertEqual(json.loads(buf.getvalue())["new_versions"], 1)
        self.assertEqual(self.run_import()["duplicates"], 1)
        self.assertEqual(self.path.read_bytes(), before)
        plan, = itinerary.events(self.c)
        self.assertEqual(plan["name"], "Blue Kite Inn")
        self.assertEqual(events.on_day(self.c, "2025-03-01")["travel"], [plan])
        self.assertEqual(history.read(self.c, {})["plans"], [plan])
        self.assertEqual(list(map(tuple, self.c.execute("SELECT source,time_source,role FROM source_events"))),
                         [("msgvault", "reservation", "plan")])
        self.assertEqual(list(map(tuple, self.c.execute("SELECT message_id,rule_number FROM mail_references"))), [(1, 1)])
        batch, = ledger.read(self.c, "msgvault")["items"]
        self.assertEqual(batch["retained"], {"plan_versions": 1})
        for result in (buf.getvalue(), json.dumps([batch, plan]), "\n".join(self.c.iterdump())):
            self.assertNotIn("omit-", result)
            self.assertNotIn("example.invalid", result)
        self.assertNotIn("message_id", json.dumps(plan))

    def test_cancellation_older_version_withdrawal_and_same_code_another_date(self):
        send(self.vault, 1, html(booking()))
        self.run_import()
        send(self.vault, 2, html(booking(status="ReservationCancelled")), "2025-01-02 00:00:00+00:00")
        self.run_import()
        self.assertFalse(itinerary.events(self.c))
        send(self.vault, 3, html(booking()), "2024-11-15 00:00:00+00:00")
        self.run_import()
        self.assertFalse(itinerary.events(self.c))
        report = removal.remove(self.c, 2)
        self.assertEqual(report["effects"]["current_replacements"], 1)
        removal.remove(self.c, 2, report["confirmation"])
        self.assertEqual(len(itinerary.events(self.c)), 1)
        self.assertEqual(self.c.execute("SELECT count(*) FROM mail_references").fetchone()[0], 2)
        with self.vault:
            self.vault.execute("UPDATE messages SET deleted_at=1 WHERE id=2")
        send(self.vault, 4, html(booking(checkinTime="2026-03-01", checkoutTime="2026-03-03")))
        self.run_import()
        self.assertEqual(len(itinerary.events(self.c)), 2)
        self.assertEqual(self.c.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_conflicts_are_atomic_and_bad_mail_is_counted(self):
        v = self.vault
        send(v, 1, html(booking()))
        send(v, 2, html(booking(status="ReservationCancelled")))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.run_import()
        self.assertFalse(itinerary.events(self.c))
        self.assertFalse(ledger.read(self.c)["items"])
        with v:
            v.execute("UPDATE message_raw SET encryption_version=1 WHERE message_id=2")
        send(v, 3, "plain")
        send(v, 4, html(booking()), stamp="omit-unzoned")
        send(v, 5, html(booking(checkinTime="invalid")))
        send(v, 6, "broken")
        send(v, 7, "too big")
        with v:
            v.execute("UPDATE message_raw SET raw_data=x'1122' WHERE message_id=6")
            v.execute("UPDATE message_raw SET raw_data=? WHERE message_id=7",
                      (zlib.compress(b"x" * (markup.MAX_BYTES+1)),))
        report = self.run_import()
        self.assertEqual((report["matched"], report["no_markup"], report["unreadable"]), (7, 1, 5))
        self.assertEqual(report["new_versions"], 1)

    def test_bad_rules_and_wrong_database_do_not_echo_input(self):
        original = self.rules.read_bytes()
        for item in ([], [self.rule, self.rule], [{"domain": "*.example.invalid", "subject": "omit"}],
                     [{"domain": "omit"}, {"subject": "omit"}], [self.rule | {"subject": ""}]):
            self.rules.write_text(json.dumps(item))
            with self.assertRaisesRegex(ValueError, "exact sender domains"):
                self.run_import()
        self.rules.write_bytes(original)
        buf = StringIO()
        with redirect_stderr(buf), self.assertRaises(SystemExit):
            cli.main(["import-msgvault", str(self.root / "test.db"), str(self.rules)])
        self.assertNotIn("omit", buf.getvalue())
        self.assertNotIn(str(self.root), buf.getvalue())
