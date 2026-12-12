"""Synthetic spatial and time windows, including ties and nested intervals."""

from math import pi
from unittest import TestCase
from unittest.mock import patch

from crumbs import agent, ask, geo, label_server, locations, places
from test_time import _new


class WindowTests(TestCase):
    def setUp(self):
        self.c = _new()
        self.addCleanup(self.c.close)

    def test_exact_nearest_crosses_date_line_and_respects_maximum_distance(self):
        c = self.c
        with c:
            c.executemany("INSERT INTO places(external_id,name,lat,lon,source) VALUES (?,?,?,?, 'fixture')",
                          [("x", "Across", 1, -179.9998), ("y", "Tie", 1, -179.9998), ("z", "Here", 1, 179.99)])
        self.assertEqual(places.nearest_name(c, 1, 179.9998)[0], "Across")
        self.assertEqual(places.nearest_name(c, 1, -179.94)[0], "Across")
        self.assertIsNone(places.nearest_name(c, 4, 179.999))
        self.assertEqual(len(places.places_within(c, 1, -179.9999, 2000)), 3)
        with patch.object(geo, "locate", return_value=None):
            self.assertEqual(label_server.geolocate(c, 1, 179.9998)["nearest_place_m"], 44)

    def test_spherical_limit_and_polar_window(self):
        self.assertAlmostEqual(geo.haversine_m(20, 30, -20, -150), 6371000 * pi, delta=1)
        self.c.execute("INSERT INTO places(external_id,name,lat,lon,source) VALUES ('x','North',89.999,-170,'fixture')")
        self.assertEqual(places.nearest_name(self.c, 89.999, 8)[0], "North")

    def test_visit_index_handles_partial_centers_moves_and_the_date_line(self):
        c = self.c
        with c:
            c.executemany("INSERT INTO visits(center_lat,center_lon,created_by) VALUES (?,?,'test')",
                          [(1, -179.9998), (1, 179.9999), (1, None), (None, 179.9999), (89.999, -170)])
        self.assertEqual(c.execute("SELECT count(*) FROM visit_bounds").fetchone()[0], 3)
        self.assertEqual([v["id"] for _, v in geo.visits_within(c, 1, 179.9998, 100)], [1, 2])
        self.assertEqual([v["id"] for _, v in geo.visits_within(c, 89.999, 8, 300)], [5])
        with c:
            c.execute("UPDATE visits SET center_lon=NULL WHERE id=1")
            c.execute("UPDATE visits SET id=6,center_lon=2 WHERE id=2")
            c.execute("UPDATE visits SET center_lon=179.9997 WHERE id=3")
            c.execute("DELETE FROM visits WHERE id=5")
        self.assertEqual([v["id"] for _, v in geo.visits_within(c, 1, 179.9998, 100)], [3])
        self.assertEqual([v["id"] for _, v in geo.visits_within(c, 1, 2, 1)], [6])
        self.assertEqual({row[0] for row in c.execute("SELECT id FROM visit_bounds")}, {3, 6})
        c.execute("DELETE FROM visits")
        c.rollback()
        self.assertEqual(len(geo.visits_within(c, 1, 2, 1)), 1)

    def test_nearby_cards_limit_preserves_total_and_skips_full_archive(self):
        c = self.c
        with c:
            c.executemany("""INSERT INTO visits(started_at,ended_at,center_lat,center_lon,created_by)
                             VALUES (?,?,35,135,'test')""",
                          [(f"2025-01-{n:02d}", f"2025-01-{n:02d}") for n in range(1, 14)])
        with patch.object(agent, "_latest_extractions", wraps=ask._latest_extractions) as reads:
            result = agent.Tools(c, 35, 135).visits_near_me()
            self.assertEqual(result["total_found"], 13)
            self.assertEqual([v["visit_id"] for v in result["visits"]], list(range(13, 7, -1)))
            reads.assert_called_once_with(c, list(range(13, 7, -1)))
        self.assertEqual(ask.ask(c, "last time I was here", 35, 135)["evidence"]["visits"], list(range(13, 8, -1)))

    def test_both_rounded_ends_and_index_padding(self):
        c = self.c
        with c:
            c.executemany("INSERT INTO visits(center_lat,center_lon,created_by) VALUES (?,?,'test')",
                          [(10.00499, -179.9951), (10.0051, 179.99999), (89.9999, 0)])
        found = geo.visits_within(c, 9.9951, 179.9951, 10, approximate=True)
        self.assertEqual([v["id"] for _, v in found], [1])
        self.assertFalse(geo.visits_within(c, 9.9951, 179.9951, 10))
        result = agent.Tools(c, 10.001, 179.997, approximate=True).visits_near_me()
        self.assertEqual(result["total_found"], 1)
        self.assertEqual(len(geo.visits_within(c, 90, -120, 5, approximate=True)), 1)

    def test_stays_nested_in_long_window_and_inclusive_two_hour_margin(self):
        c = self.c
        with c:
            c.execute("INSERT INTO visits(started_utc,ended_utc,center_lat,center_lon,created_by) "
                      "VALUES ('2025-03-01 12:00:00','2025-03-01 13:00:00',35,135,'synthetic')")
            c.executemany("INSERT INTO stays(started_at,ended_at,center_lat,center_lon,point_count,created_by) "
                          "VALUES ('2025-03-01 ' || ?, '2025-03-01 ' || ?, 35, 135, 2, 'synthetic')",
                          [("02:00:00", "18:00:00"), ("09:00:00", "09:59:59"), ("09:30:00", "10:00:00"),
                           ("15:00:00", "15:30:00"), ("15:00:01", "15:30:00")])
        self.assertEqual(locations.correlate(c)["links"], 3)
        self.assertEqual(dict(c.execute("SELECT stay_id,time_relation FROM visit_stays")),
                         {1: "overlap", 3: "near", 4: "near"})
