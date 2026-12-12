"""TripIt-style iCalendar generated from fictional schedule details."""
from pathlib import Path
import tempfile
from unittest import TestCase

from crumbs import itinerary
from test_checkins import fixture


def event(uid, summary, start=":20250601T090000Z", end=":20250601T110000Z", extra="", sequence=0):
    return (f"BEGIN:VEVENT\nUID:{uid}@tripit.invalid\nDTSTAMP:20250501T000000Z\nSEQUENCE:{sequence}\n"
            f"DTSTART{start}\nDTEND{end}\nSUMMARY:{summary}\n{extra}"
            "DESCRIPTION:Excluded note and booking link\nLOCATION:Excluded address\nEND:VEVENT\n")


def calendar(*entries):
    return ("BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Synthetic//Calendar//EN\n"
            + "".join(entries) + "END:VCALENDAR\n").replace("\n", "\r\n")


class ItineraryTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "private-name.ics"

    def load(self, *entries):
        self.file.write_text(calendar(*entries))
        return itinerary.import_tripit(self.c, self.file)

    def test_distinct_precision_folding_and_minimization(self):
        records = [
            event("flight", "ZZ345 AAA to BBB", extra="GEO:12.25;-90.75\n"),
            event("in", "Check-in: Synthetic\\,\n  Inn", ";VALUE=DATE:20250601", ";VALUE=DATE:20250602"),
            event("out", "Check-out: Synthetic Inn", ";TZID=Asia/Tokyo:20250602T100000",
                  ";TZID=Asia/Tokyo:20250602T110000"),
            event("other", "Excluded meeting", ":20250602T130000", ":20250602T140000"),
        ]
        stats = self.load(*records)
        self.assertEqual(stats["date_only"], 1)
        self.assertEqual(self.load(*records)["added"], 0)
        active = {r["kind"]: r for r in itinerary.events(self.c)}
        self.assertEqual(len(active), 4)
        self.assertEqual(active["flight"]["flight_number"], "ZZ345")
        self.assertEqual(active["flight"]["destination"], "BBB")
        self.assertNotIn("lat", active["flight"])
        self.assertIsNone(active["lodging_in"]["starts_utc"])
        self.assertEqual(active["lodging_in"]["name"], "Synthetic, Inn")
        self.assertEqual(active["lodging_out"]["starts_utc"], "2025-06-02 01:00:00")
        self.assertEqual(active["event"]["time_kind"], "floating")
        self.assertIsNone(active["event"]["starts_utc"])
        dump = "\n".join(self.c.iterdump())
        for forbidden in ("@tripit.invalid", "Excluded", self.file.name):
            self.assertNotIn(forbidden, dump)

    def test_cancel_revision_and_old_replay(self):
        initial = event("leg", "ZZ001 AAA to BBB")
        self.load(initial)
        self.assertEqual(self.load(event("leg", "ZZ002 AAA to BBB", sequence=1))["revised"], 1)
        self.assertEqual(itinerary.events(self.c)[0]["flight_number"], "ZZ002")
        self.load(event("leg", "ZZ002 AAA to BBB", extra="STATUS:CANCELLED\n", sequence=2))
        self.assertEqual(self.load(initial)["older"], 1)
        self.assertEqual(itinerary.events(self.c), [])
        self.assertEqual(self.c.execute("SELECT count(*) FROM itinerary_observations").fetchone()[0], 3)

    def test_reject_unsupported_or_conflicting_input_atomically(self):
        first = event("a", "ZZ001 AAA to BBB")
        for other in (event("a", "ZZ002 AAA to BBB"), event("b", "Test", extra="RRULE:FREQ=DAILY\n"),
                      event("b", "Test", extra="GEO:99;0\n"), event("b", "Test", end=":20250601T090000"),
                      event("b", "Test").replace("@tripit.", "@another.")):
            with self.assertRaises(ValueError) as error:
                self.load(first, other)
            self.assertNotIn("Excluded", str(error.exception))
            self.assertEqual(itinerary.events(self.c), [])
