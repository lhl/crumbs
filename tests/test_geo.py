"""Synthetic spatial and time windows, including ties and nested intervals."""

from math import pi
from unittest import TestCase
from unittest.mock import patch

from crumbs import geo, label_server, locations, places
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
