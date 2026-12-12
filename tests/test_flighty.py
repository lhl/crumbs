"""Generated flight records. Airport codes and time zones are public reference data."""
import csv
from pathlib import Path
import tempfile
from unittest import TestCase

from crumbs import flighty, itinerary
from test_checkins import fixture


def flight(**changes):
    return {
        "Date": "2025-06-01", "Airline": "ZZZ", "Flight": "012", "From": "JFK", "To": "LHR",
        "Flight Flighty ID": "omit-identifier", "Canceled": "false", "Diverted To": "",
        "Gate Departure (Scheduled)": "2025-06-01T17:30", "Gate Arrival (Scheduled)": "2025-06-02T05:45",
        "Gate Departure (Actual)": "", "Gate Arrival (Actual)": "", "Take off (Actual)": "",
        "Landing (Actual)": "", "Notes": "omit-note, two\nlines", "Seat": "omit-seat", "PNR": "omit-ref",
        **changes}


def write_csv(path, *entries):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=entries[0].keys())
        writer.writeheader()
        writer.writerows(entries)


class FlightyTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "omit-file.csv"

    def load(self, *entries):
        write_csv(self.path, *entries)
        return flighty.import_flighty(self.c, self.path)

    def test_airport_zone_resolution_and_minimization(self):
        self.assertEqual(self.load(flight())["new"], 1)
        self.assertEqual(self.load(flight())["new"], 0)
        item, = itinerary.events(self.c)
        self.assertEqual(item["flight_number"], "ZZZ012")
        self.assertEqual((item["starts_utc"], item["ends_utc"]), ("2025-06-01 21:30:00", "2025-06-02 04:45:00"))
        self.assertEqual(item["times"]["scheduled"]["departure"]["zone"], "America/New_York")
        self.assertNotIn("actual", item["times"])
        self.assertNotIn("omit-", "\n".join(self.c.iterdump()))
        self.assertNotIn("omit-", str(item))
        self.assertTrue(itinerary.overlaps(item, {"started_utc": "2025-06-02 03:00:00", "ended_utc": "2025-06-02 08:00:00"}))

    def test_diversion_actual_and_schedule_are_separate(self):
        self.load(flight())
        changed = flight(**{"Diverted To": "CDG", "Take off (Actual)": "2025-06-01T17:56",
                            "Landing (Actual)": "2025-06-02T07:00"})
        self.assertEqual(self.load(changed)["revised"], 1)
        item, = itinerary.events(self.c)
        self.assertEqual(item["destination"], "LHR")
        self.assertEqual(item["ends_utc"], "2025-06-02 05:00:00")
        self.assertEqual(item["times"]["actual"]["arrival"]["airport"], "CDG")
        self.assertEqual(item["times"]["actual"]["arrival"]["basis"], "landing")
        self.assertEqual(item["times"]["scheduled"]["arrival"]["airport"], "LHR")
        self.assertEqual(self.load(flight(Canceled="true"))["cancelled"], 1)
        self.assertEqual(self.load(changed)["revised"], 0)
        self.assertEqual(itinerary.events(self.c), [])
        self.assertEqual(self.c.execute("SELECT count(*) FROM flight_observations").fetchone()[0], 3)

    def test_unresolved_times_do_not_change_a_trip(self):
        for row in [flight(**{"Gate Departure (Scheduled)": "2025-11-02T01:30"}),
                    flight(**{"Gate Departure (Scheduled)": "2025-03-09T02:30"}),
                    flight(**{"Gate Departure (Scheduled)": "2025-06-01T00:00",
                              "Gate Arrival (Scheduled)": "2025-06-01T00:00"}),
                    flight(From="QQQ"), flight(**{"Gate Arrival (Actual)": "2025-06-02T05:55"}),
                    flight(**{"Gate Departure (Scheduled)": "", "Gate Arrival (Scheduled)": ""})]:
            self.load(row)
            item, = itinerary.events(self.c)
            self.assertIsNone(item["starts_utc"])
            self.assertFalse(itinerary.overlaps(item, {}))

    def test_no_uid_date_fallback_and_dateline(self):
        row = flight(**{"From": "NRT", "To": "LAX", "Flight Flighty ID": "",
                       "Gate Departure (Scheduled)": "2025-06-01T16:30",
                       "Gate Arrival (Scheduled)": "2025-06-01T11:00"})
        del row["Date"]
        self.load(row)
        item, = itinerary.events(self.c)
        self.assertLess(item["starts_utc"], item["ends_utc"])
        self.assertGreater(item["starts_at"], item["ends_at"])
        self.assertEqual(self.load(row)["new"], 0)

    def test_conflicts_and_bad_input_rollback_without_field_leaks(self):
        for other in (flight(Flight="333"), flight(From="omit-airport"), flight(Canceled="omit-cancel"),
                      flight(**{"Gate Departure (Scheduled)": "omit-time"})):
            with self.assertRaisesRegex(ValueError, "record 2") as err:
                self.load(flight(), other)
            self.assertNotIn("omit", str(err.exception))
            self.assertEqual(itinerary.events(self.c), [])
        self.path.write_bytes(b'\x80omit-data')
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            flighty.import_flighty(self.c, self.path)
        self.assertFalse(self.c.execute("SELECT 1 FROM source_imports WHERE kind='flighty'").fetchone())
