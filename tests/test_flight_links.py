"""Fictional photo stops near public airports. No assumptions about boarding."""

import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from crumbs import flighty, history, itinerary
from test_checkins import fixture
from test_flighty import flight, write_csv
from test_history import add_trip
from test_itinerary import calendar, event


def airport_stops(c):
    # JFK at 17:30 EDT → LHR at 05:45 BST, crossing local midnight.
    add_trip(c)
    with c:
        c.execute("""UPDATE trips SET started_at='2025-06-01 15:00:00',ended_at='2025-06-02 07:00:00',
                     started_utc='2025-06-01 19:00:00',ended_utc='2025-06-02 06:00:00' WHERE id=5""")
        c.execute("""UPDATE visits SET center_lat=40.641,center_lon=-73.78,local_date='2025-06-01',
                     started_at='2025-06-01 15:00:00',ended_at='2025-06-01 16:00:00',
                     started_utc='2025-06-01 19:00:00',ended_utc='2025-06-01 20:00:00' WHERE id=1""")
        c.execute("""UPDATE visits SET center_lat=51.47,center_lon=-0.46,local_date='2025-06-02',
                     started_at='2025-06-02 06:30:00',ended_at='2025-06-02 07:00:00',
                     started_utc='2025-06-02 05:30:00',ended_utc='2025-06-02 06:00:00' WHERE id=2""")


class FlightLinksTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        airport_stops(self.c)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def load(self, **changes):
        path = self.root / "fixture.csv"
        write_csv(path, flight(**changes))
        flighty.import_flighty(self.c, path)

    def links(self):
        return history.read(self.c, {"trip": ["5"]})["flight_connections"]

    def test_crossing_midnight_link_is_private_and_paginated_once(self):
        self.load()
        revs = dict(self.c.execute("SELECT dataset,revision FROM revisions"))
        with patch.object(history, "PAGE_SIZE", 1):
            item, = self.links()
            self.assertNotIn("flight_connections", history.read(self.c, {"trip": ["5"], "offset": ["1"]}))
        self.assertEqual((item["provider"], item["basis"]), ("flighty", "scheduled"))
        self.assertEqual((item["departure"], item["arrival"]), ("2025-06-01 17:30-04:00", "2025-06-02 05:45+01:00"))
        self.assertEqual((item["before"]["visit_id"], item["before"]["gap_seconds"]), (1, 5400))
        self.assertEqual((item["after"]["visit_id"], item["after"]["gap_seconds"]), (2, 2700))
        self.assertLess(item["before"]["distance_km"], 1)
        self.assertEqual(revs, dict(self.c.execute("SELECT dataset,revision FROM revisions")))
        self.assertNotIn("omit", json.dumps(item))
        self.assertNotIn("center_", json.dumps(item))
        self.load(Canceled="true")
        self.assertEqual(self.links(), [])

    def test_no_fallback_to_schedule_on_partial_actual_and_diversion(self):
        self.load(**{"Gate Departure (Actual)": "2025-06-01T17:50"})
        self.assertEqual(self.links(), [])
        times = {"Gate Departure (Actual)": "2025-06-01T17:50", "Gate Arrival (Actual)": "2025-06-02T06:15"}
        self.load(**times)
        self.assertEqual(self.links()[0]["basis"], "actual")
        self.load(**times, **{"Diverted To": "CDG"})
        self.assertEqual(self.links(), [])
        self.c.execute("UPDATE visits SET center_lat=49.01,center_lon=2.55 WHERE id=2")
        item, = self.links()
        self.assertEqual(item["destination"], "CDG")
        self.assertTrue(item["diverted"])

    def test_time_distance_route_and_intervening_observations(self):
        self.load()
        for clause in ("center_lat=NULL WHERE id=1", "center_lat=1 WHERE id=2",
                       "started_utc='2025-06-02 04:44:59' WHERE id=2",
                       "ended_utc='2025-06-01 21:30:01' WHERE id=1",
                       "started_utc='2025-06-02 17:00:00' WHERE id=2",
                       "started_utc='2025-06-01 22:00:00' WHERE id=3",
                       "started_utc='2025-06-01 19:00:00' WHERE id=3",
                       "started_utc='2025-06-01 17:00:00',ended_utc='2025-06-02 00:30:00' WHERE id=3",
                       "started_utc='2025-06-02 05:30:00' WHERE id=3"):
            self.c.execute("SAVEPOINT edits")
            self.c.execute("UPDATE visits SET " + clause)
            self.assertEqual(self.links(), [], clause)
            self.c.execute("ROLLBACK TO edits")
            self.c.execute("RELEASE edits")
        self.load(**{"From": "QZZ"})
        self.assertEqual(self.links(), [])

    def test_unassigned_endpoint_allowed_but_never_another_trip(self):
        self.load()
        self.c.execute("DELETE FROM trip_visits WHERE visit_id=1")
        item, = self.links()
        self.assertFalse(item["before"]["in_trip"])
        self.assertTrue(item["after"]["in_trip"])
        self.c.execute("INSERT INTO trips(id,name,created_by) VALUES(6,'Other','test')")
        self.c.execute("INSERT INTO trip_visits VALUES(6,1)")
        self.assertEqual(self.links(), [])

    def test_each_source_keeps_its_own_clock_evidence(self):
        self.load()
        path = self.root / "test.ics"
        path.write_text(calendar(
            event("a", "ZZZ 012 JFK to LHR", ":20250601T213000Z", ":20250602T044500Z"),
            event("b", "ZZZ 012 JFK to LHR", ":20250601T213000", ":20250602T044500"),
            event("c", "ZZZ 012 JFK to LHR", ":20250601T213000Z", ":20250602T044500Z",
                  extra="STATUS:TENTATIVE\n")))
        itinerary.import_tripit(self.c, path)
        self.assertEqual(sorted(r["provider"] for r in self.links()), ["flighty", "tripit"])
