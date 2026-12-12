"""Trip leg reconstruction from synthetic stops and public town centers."""

import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import history, lodging, segments
from test_checkins import fixture
from test_history import add_trip
from test_lodging import add_night


class SegmentTests(TestCase):
    def setUp(self):
        self.c = c = fixture()
        self.addCleanup(c.close)
        c.execute("PRAGMA foreign_keys=ON")
        add_trip(c)
        add_night(c)

    def test_night_anchors_an_area_without_confirming_a_stay(self):
        c = self.c
        report = segments.build(c)
        self.assertEqual(report, {"segments": 1, "unknown": 0, "visits": 2, "nights": 1, "untimed": 0})
        leg, = history.read(c, {"trip": ["5"]})["segments"]
        self.assertEqual((leg["area"], leg["zone"], leg["basis"]), ("Kyoto", "Asia/Tokyo", "overnight"))
        self.assertEqual((leg["nights"], leg["confirmed"], leg["visits"]), (1, 0, 2))
        self.assertNotIn("lat", json.dumps(leg))
        self.assertEqual(leg["point"], [135.8, 35.0])
        self.assertNotIn("135.7681", json.dumps(leg))
        page = history.read(c, {"segment": [str(leg["id"])]})
        self.assertEqual(page["total"], 2)
        self.assertNotIn("plans", page)
        night, = page["lodging"]["nights"]
        saved = lodging.review(c, night["review"]["key"], 0, "stay")
        self.assertEqual(segments.outline(c, 5)[0]["confirmed"], 1)
        lodging.review(c, saved["key"], saved["revision"], "dismiss")
        self.assertEqual(segments.outline(c, 5)[0]["confirmed"], 0)
        self.assertEqual(segments.outline(c, 5)[0]["nights"], 1)

    def test_separate_legs_gap_and_invalidation(self):
        c = self.c
        with c:
            c.execute("DELETE FROM stays")
            c.execute("UPDATE visits SET center_lat=34.6937,center_lon=135.5023 WHERE id=2")
        segments.build(c)
        first, last = segments.outline(c, 5)
        self.assertEqual(first["area"], "Kyoto")
        self.assertNotEqual(last["area"], first["area"])
        self.assertEqual(history.read(c, {"segment": [str(last["id"])]})["stops"][0]["visit_id"], 2)
        with c:
            c.execute("UPDATE visits SET center_lon=NULL WHERE id=2")
        self.assertEqual(segments.outline(c, 5), [])
        segments.build(c)
        with self.assertRaises(LookupError):
            history.read(c, {"segment": [str(last["id"])]})
        self.assertEqual(segments.outline(c, 5)[1]["confidence"], "unknown")
        self.assertIsNone(segments.outline(c, 5)[1]["point"])
        with c:
            c.execute("""UPDATE visits SET center_lat=35.0116,center_lon=135.7681,
                         started_utc='2025-11-29 01:00:00',ended_utc='2025-11-29 02:00:00' WHERE id=2""")
        segments.build(c)
        self.assertEqual(len(segments.outline(c, 5)), 2)
        self.assertEqual(c.execute("SELECT count(*) FROM segment_visits").fetchone()[0], 2)
        with c:
            c.execute("DELETE FROM trip_visits")
            c.execute("DELETE FROM trips")
        self.assertFalse(list(c.execute("SELECT * FROM segment_visits")))
        self.assertFalse(list(c.execute("PRAGMA foreign_key_check")))

    def test_dwell_without_a_timed_photo_has_its_own_view(self):
        c = self.c
        with c:
            c.execute("UPDATE visits SET started_utc=NULL")
        self.assertEqual(segments.build(c)["untimed"], 2)
        leg, = segments.outline(c, 5)
        self.assertEqual(leg["visits"], 0)
        self.assertIsNone(leg["point"])
        page = history.read(c, {"segment": [str(leg["id"])]})
        self.assertEqual(page["total"], 0)
        self.assertEqual(page["lodging"]["nights"][0]["night"], "2025-11-24")
        with self.assertRaises(ValueError):
            history.read(c, {"segment": ["1"], "trip": ["5"]})

    def test_previous_evening_after_a_midnight_photo(self):
        c = self.c
        with c:
            c.execute("DELETE FROM trip_visits WHERE visit_id=1")
            c.execute("""UPDATE visits SET started_utc='2025-11-24 16:00:00',ended_utc='2025-11-24 17:00:00',
                         started_at='2025-11-25 01:00:00' WHERE id=2""")
        segments.build(c)
        leg, = segments.outline(c, 5)
        self.assertEqual((leg["first_day"], leg["last_day"]), ("2025-11-24", "2025-11-25"))

    def test_fixed_anchor_and_country_boundaries(self):
        def point(lon):
            stamp = "2025-01-01 00:00:00"
            return dict(area="Town", country="JP", lat=35.0, lon=lon, zone="Asia/Tokyo", start=stamp, end=stamp)

        points = [point(135.0), point(135.2), point(135.4)]
        self.assertEqual([len(s) for s in segments._legs(points)], [2, 1])
        points[1]["country"] = "ZZ"
        self.assertEqual(len(list(segments._legs(points))), 3)
        with patch("crumbs.geo.locate", return_value={"city": "Distant", "distance_m": 40001}):
            self.assertEqual(segments.build(self.c)["unknown"], 1)
        self.assertIsNone(segments.outline(self.c, 5)[0]["area"])
        self.assertIsNone(segments.outline(self.c, 5)[0]["point"])
