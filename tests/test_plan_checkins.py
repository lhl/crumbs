"""Local time and distance comparisons on fictional travel and check-ins."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from crumbs import flighty, foursquare, itinerary, plan_checkins
from crumbs.timeutil import utc_ms
from test_checkins import fixture
from test_flighty import flight, write_csv
from test_itinerary import calendar, event


def observation(conn, key, instant, point, offset=0, name="Paper stand", category="Newsstand"):
    row = {"id": "omit-" + str(key), "createdAt": utc_ms(str(instant)) // 1000,
           "venue": {"id": "omit-venue", "name": name,
                     "location": {"lat": point[0], "lng": point[1]},
                     "categories": [{"name": category, "primary": True}]}}
    if offset is not None:
        row["timeZoneOffset"] = offset
    with conn:
        foursquare._store(conn, [foursquare._record(row)], 1)


class PlanCheckinsTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def tripit(self, *entries):
        itinerary.import_bytes(self.c, calendar(*entries).encode(), tripit=True)

    def flighty(self, **changes):
        path = self.root / "scheduled.csv"
        write_csv(path, flight(**changes))
        flighty.import_flighty(self.c, path)

    def test_current_checkins_before_and_after_only_with_local_clocks(self):
        self.tripit(event("flight", "ZZ123 JFK to LHR", ":20250601T213000Z", ":20250602T044500Z"))
        before, after = flighty.airport_point("JFK"), flighty.airport_point("LHR")
        dep, arr = datetime(2025, 6, 1, 21, 30), datetime(2025, 6, 2, 4, 45)
        for n, gap in enumerate((21601, 21600, 1800, 900, 0, -1)):
            observation(self.c, n, dep - timedelta(seconds=gap), before, -240, f"Station {n}")
        observation(self.c, 10, dep, (before[0]+.05, before[1]))
        observation(self.c, 11, dep, after)
        observation(self.c, 12, arr, before)
        observation(self.c, 13, arr, after, None)
        observation(self.c, 14, arr + timedelta(hours=6), after, 60)
        observation(self.c, 15, arr - timedelta(seconds=1), after)
        observation(self.c, 16, arr + timedelta(seconds=21601), after)
        previous = self.c.total_changes
        plan, = plan_checkins.read(self.c)
        self.assertEqual(plan, plan_checkins.read(self.c, "tripit", plan["id"]))
        self.assertNotIn("nearby_checkins", itinerary.events(self.c)[0])
        self.assertEqual(self.c.total_changes, previous)
        self.assertNotIn("omit", json.dumps(plan))
        info = plan["nearby_checkins"]
        self.assertEqual((info["basis"], info["origin"], info["destination"]), ("scheduled", "JFK", "LHR"))
        self.assertEqual((info["before"]["total"], info["after"]["total"]), (4, 2))
        self.assertEqual([i["gap_seconds"] for i in info["before"]["items"]], [0, 900, 1800])
        item = info["before"]["items"][0]
        self.assertEqual(item["time"], "2025-06-01 17:30:00")
        self.assertEqual(set(item), {"time", "id", "name", "category", "checked_utc", "offset_min", "distance_m", "gap_seconds"})
        a, b = info["after"]["items"]
        self.assertEqual(a["time"], a["checked_utc"])
        self.assertIsNone(a["offset_min"])
        self.assertEqual(b["time"], "2025-06-02 11:45:00")
        observation(self.c, 13, arr, before)
        self.assertEqual(plan_checkins.read(self.c)[0]["nearby_checkins"]["after"]["total"], 1)
        with self.assertRaises(LookupError):
            plan_checkins.read(self.c, "flighty", plan["id"])
        self.tripit(event("flight", "ZZ123 JFK to LHR", extra="STATUS:CANCELLED\n", sequence=1))
        with self.assertRaises(LookupError):
            plan_checkins.read(self.c, "tripit", plan["id"])

    def test_unknown_route_and_clock_or_tentative_have_no_comparison(self):
        self.tripit(event("one", "ZZ123 JFK to LHR", extra="STATUS:TENTATIVE\n"),
                    event("two", "ZZ123 JFK to LHR", ";VALUE=DATE:20250601", ";VALUE=DATE:20250602"),
                    event("three", "ZZ123 JFK to JFK"),
                    event("four", "ZZ123 JFK to LHR", ":20250601T140000", ":20250601T210000"),
                    event("five", "ZZ123 JFK to LHR", ":20250601T140000Z", ":20250603T210000Z"))
        records = plan_checkins.read(self.c)
        self.assertEqual(len(records), 5)
        self.assertTrue(all(p["nearby_checkins"] is None for p in records))

    def test_actual_diversion_uses_revised_endpoint(self):
        self.flighty(**{"Diverted To": "CDG"})
        self.assertIsNone(plan_checkins.read(self.c)[0]["nearby_checkins"])
        self.flighty(**{"Diverted To": "CDG", "Gate Departure (Actual)": "2025-06-01T17:40",
                        "Gate Arrival (Actual)": "2025-06-02T07:30"})
        observation(self.c, "plan", "2025-06-02 06:00:00", flighty.airport_point("LHR"))
        observation(self.c, "actual", "2025-06-02 06:00:00", flighty.airport_point("CDG"), 120)
        plan, = plan_checkins.read(self.c)
        info = plan["nearby_checkins"]
        self.assertEqual((info["basis"], info["destination"]), ("actual", "CDG"))
        self.assertEqual(info["before"], {"total": 0, "items": []})
        self.assertEqual(info["after"]["total"], 1)
        self.assertEqual(info["after"]["items"][0]["gap_seconds"], 1800)

    def test_hotel_checkins_need_local_dates_distance_and_lodging_category(self):
        point = 35.01, 135.76
        coords = "GEO:35.01;135.76\n"
        self.tripit(event("in", "Check-in: Paper Inn", ";VALUE=DATE:20250601", ";VALUE=DATE:20250602", coords),
                    event("out", "Check-out: Paper Inn", ";VALUE=DATE:20250603", ";VALUE=DATE:20250604", coords))
        observation(self.c, 1, "2025-05-31 10:00:00", point, 840, "ＰＡＰＥＲ-Inn", "Hotel")
        observation(self.c, 2, "2025-06-04 13:59:59", point, -840, "Another", "HOSTEL")
        observation(self.c, 3, "2025-06-02 18:00:00", (35.011, 135.76), 0, None, "Inn")
        observation(self.c, 4, "2025-06-01 12:00:00", (35.0112, 135.76), 0, "Paper Inn", "Hotel")
        observation(self.c, 5, "2025-05-31 09:59:59", point, 840, "Paper Inn", "Hotel")
        observation(self.c, 6, "2025-06-04 14:00:00", point, -840, "Paper Inn", "Hotel")
        observation(self.c, 7, "2025-06-02 12:00:00", point, None, "Paper Inn", "Hotel")
        observation(self.c, 8, "2025-06-02 12:00:00", point, 0, "Paper Inn", "Hotel Bar")
        observation(self.c, 9, "2025-06-02 12:00:00", (35.012, 135.76), 0, "Paper Inn", "Hotel")
        start, end = plan_checkins.read(self.c)
        info = start["nearby_checkins"]
        self.assertEqual(end["nearby_checkins"], info)
        self.assertEqual(info["events"], [start["id"], end["id"]])
        self.assertEqual(plan_checkins.read(self.c, "tripit", end["id"]), end)
        self.assertEqual((info["arrival"], info["departure"]), ("2025-06-01", "2025-06-03"))
        self.assertEqual((info["total"], info["name_matches"], info["radius_m"]), (4, 2, 150))
        self.assertEqual([r["names_agree"] for r in info["items"]], [True, False, None])
        self.assertNotIn("omit", json.dumps(info))
        self.assertNotIn("lat", json.dumps(info))
        self.assertNotIn("lon", json.dumps(info))
        self.tripit(event("out", "Check-out: Paper Inn", extra="STATUS:CANCELLED\n", sequence=1))
        self.assertIsNone(plan_checkins.read(self.c, "tripit", start["id"])["nearby_checkins"])

    def test_tentative_marker_cannot_be_used_or_skipped_for_an_older_pair(self):
        coords = "GEO:35.01;135.76\n"
        self.tripit(event("in", "Check-in: Test Inn", ";VALUE=DATE:20250601", ";VALUE=DATE:20250602", coords),
                    event("maybe", "Check-in: Test Inn", ";VALUE=DATE:20250602", ";VALUE=DATE:20250603",
                          coords + "STATUS:TENTATIVE\n"),
                    event("out", "Check-out: Test Inn", ";VALUE=DATE:20250603", ";VALUE=DATE:20250604", coords))
        self.assertEqual(itinerary.lodging_spans(self.c), [])
        self.assertEqual([p["nearby_checkins"] for p in plan_checkins.read(self.c)], [None] * 3)
        self.tripit(event("maybe", "Check-in: Test Inn", ";VALUE=DATE:20250602", ";VALUE=DATE:20250603",
                          coords, sequence=1))
        first, second, last = plan_checkins.read(self.c)
        self.assertIsNone(first["nearby_checkins"])
        self.assertEqual(second["nearby_checkins"]["total"], 0)
        self.assertEqual(last["nearby_checkins"]["items"], [])
