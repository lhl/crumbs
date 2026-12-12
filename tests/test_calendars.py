"""Synthetic local iCalendar events. Plans never establish observed travel."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from crumbs import events, history, itinerary, sources
from crumbs.sources import ledger, removal
from test_checkins import fixture
from test_itinerary import calendar, event


def meeting(*args, **kwargs):
    return event(*args, **kwargs).replace("@tripit.invalid", "@calendar.invalid")


class CalendarTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.path = Path(self.enterContext(TemporaryDirectory())) / "omit.ics"

    def load(self, *items, method="PUBLISH"):
        self.path.write_text(calendar(*items).replace("VERSION:2.0", f"VERSION:2.0\r\nMETHOD:{method}"))
        return itinerary.import_calendar(self.c, self.path)

    def test_schedule_only_and_isolated_from_travel_providers(self):
        c = self.c
        records = [
            meeting("day", "Kite workshop", start=";VALUE=DATE:20250601", end=";VALUE=DATE:20250604",
                    extra="GEO:35;135\nATTENDEE:mailto:omit\nORGANIZER:mailto:omit\nURL:https://omit.invalid/\n"),
            meeting("flight", "ZZ012 JFK to LHR", start=";TZID=Asia/Tokyo:20250601T013000",
                    end=";TZID=Asia/Tokyo:20250601T024500"),
            meeting("hotel", "Check-in: North Wind Inn", start=":20250601T134500", end=":20250601T150000"),
        ]
        self.assertEqual(self.load(*records)["kinds"], {"event": 3})
        self.assertEqual(self.load(*records)["added"], 0)
        self.assertEqual(len(ledger.read(c, "calendar")["items"]), 1)
        self.assertEqual(events.calendar(c)["counts"]["calendar"], 3)
        self.assertFalse(c.execute("SELECT 1 FROM itinerary_events WHERE lat IS NOT NULL OR lon IS NOT NULL").fetchone())
        by_time = {r["time_kind"]: r for r in events.on_day(c, "2025-06-01")["travel"]}
        self.assertEqual(by_time["date"]["name"], "Kite workshop")
        self.assertIsNone(by_time["floating"]["starts_utc"])
        self.assertEqual(by_time["timed"]["starts_utc"], "2025-05-31 16:30:00")
        self.assertIsNone(by_time["timed"]["flight_number"])
        self.assertFalse(itinerary.lodging_spans(c))
        self.assertIn("Kite workshop", str(history.read(c, {})["plans"]))
        self.assertNotIn("omit", "\n".join(c.iterdump()))
        self.assertNotIn("Excluded", "\n".join(c.iterdump()))
        self.assertNotIn("@calendar.invalid", "\n".join(c.iterdump()))
        self.path.write_text(calendar(event("flight", "ZZ012 JFK to LHR")))
        with self.assertRaises(ValueError):
            itinerary.import_calendar(c, self.path)
        itinerary.import_tripit(c, self.path)
        records = {r["key"]: r["records"] for r in sources.inventory(c)}
        self.assertEqual((records["calendar"], records["tripit"]), (3, 1))

    def test_status_revisions_cancellation_without_date_and_removal(self):
        c = self.c
        first = meeting("one", "Early lunch")
        self.load(first, method="REQUEST")
        self.assertEqual(self.load(meeting("one", "Later lunch", sequence=1))["revised"], 1)
        cancel = ("BEGIN:VEVENT\nUID:one@calendar.invalid\nDTSTAMP:20250502T000000Z\nSEQUENCE:2\nEND:VEVENT\n")
        self.assertEqual(self.load(cancel, method="CANCEL")["revised"], 1)
        self.assertEqual(self.load(first, method="REQUEST")["older"], 1)
        self.assertEqual(itinerary.events(c), [])
        batch = ledger.read(c, "calendar")["items"][0]
        preview = removal.remove(c, batch["id"])
        self.assertEqual(preview["effects"]["current_replacements"], 1)
        removal.remove(c, batch["id"], preview["confirmation"])
        self.assertEqual(itinerary.events(c)[0]["name"], "Later lunch")

    def test_omit_private_classified_or_risky_titles_and_count_recurring(self):
        result = self.load(
            meeting("class", "omit", extra="CLASS:PRIVATE\n"),
            meeting("url", "https://omit.invalid/"),
            meeting("codes", "Booking 1234 omit"),
            meeting("series", "omit series", extra="RRULE:FREQ=DAILY;COUNT=2\n"),
            meeting("series", "omit instance", extra="RECURRENCE-ID:20250602T090000Z\n"))
        self.assertEqual((result["events"], result["skipped_recurring"]), (3, 2))
        self.assertTrue(all(not e["name"] for e in itinerary.events(self.c)))
        self.assertNotIn("omit", "\n".join(self.c.iterdump()))
        with self.assertRaisesRegex(ValueError, "Recurring"):
            self.load(meeting("only", "unavailable", extra="RRULE:FREQ=WEEKLY\n"))

    def test_unsupported_or_conflicting_event_never_writes_a_partial_schedule(self):
        first = meeting("a", "Test")
        for other in (meeting("a", "omit"), meeting("b", "omit", start=";TZID=No/Such:20250601T090000"),
                      meeting("c", "omit").replace("DTSTAMP:", "X-IGNORED:"), event("d", "omit")):
            with self.assertRaises(ValueError) as err:
                self.load(first, other)
            self.assertNotIn("omit", str(err.exception))
        with self.assertRaises(ValueError):
            self.load(first, method="REPLY")
        self.assertEqual(itinerary.events(self.c), [])
        self.assertFalse(ledger.read(self.c, "calendar")["items"])
