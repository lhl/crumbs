"""Stops, home periods, and away-from-home trips (AUDIT BUG-11, BUG-12).
Synthetic data only; places are public city centers."""
import sqlite3
import unittest
from datetime import date, timedelta

from crumbs import db
from crumbs.group import group_all

HOME = (35.0100, 135.7600)     # Kyoto-ish
TAIPEI = (25.0330, 121.5650)


class Store:
    def __init__(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        db.init_schema(self.c)
        self.c.execute("INSERT INTO source_imports (id,kind,scope,source_ref) VALUES (1,'photos','synthetic','synthetic')")
        self.n = 0

    def photo(self, local, pos=None, offset=540):
        self.n += 1
        lat, lon = pos or (None, None)
        self.c.execute(
            "INSERT INTO media_items (id,content_hash,source_path,rel_path,captured_at_source,captured_local,"
            "captured_offset_min,captured_precision,gps_lat,gps_lon,import_id) "
            "VALUES (?,?,'synthetic','synthetic.jpg','exif',?,?,'second',?,?,1)",
            (self.n, f"h{self.n}", local, offset, lat, lon))
        return self.n


def _members(c, visit_id):
    return [r[0] for r in c.execute("SELECT media_id FROM visit_media WHERE visit_id = ? ORDER BY media_id", (visit_id,))]


class StopTests(unittest.TestCase):
    def test_a_day_becomes_stops(self):
        s = Store()
        a = [s.photo(f"2025-01-01 12:{m:02d}:00", (35.0, 135.0)) for m in (0, 10, 20)]   # lunch
        b = s.photo("2025-01-01 12:25:00")                                              # no GPS: joins lunch
        c1 = s.photo("2025-01-01 12:30:00", (35.0045, 135.0))                           # 500 m away: new stop
        d = s.photo("2025-01-01 14:00:00", (35.0045, 135.0))                            # 90 min later: new stop
        out = group_all(s.c)
        self.assertEqual(out["visits"], 3)
        visits = [r[0] for r in s.c.execute("SELECT id FROM visits ORDER BY started_utc")]
        self.assertEqual([_members(s.c, v) for v in visits], [[*a, b], [c1], [d]])
        row = s.c.execute("SELECT local_date, center_lat FROM visits WHERE id = ?", (visits[0],)).fetchone()
        self.assertEqual(tuple(row), ("2025-01-01", 35.0))


class HomeTripTests(unittest.TestCase):
    def test_move_across_a_trip_ends_at_the_last_away_stop_for_that_day(self):
        s = Store()
        self.addCleanup(s.c.close)
        for day in range(5, 21):
            s.photo(f"2025-01-{day:02d} 23:00:00", HOME)
            s.photo(f"2025-02-{day:02d} 23:00:00", TAIPEI, offset=480)
        before = s.photo("2025-01-31 09:00:00", HOME)
        outbound = s.photo("2025-01-31 15:00:00", (35.68, 139.76))
        last_away = s.photo("2025-02-01 10:00:00", HOME)
        after = s.photo("2025-02-01 19:00:00", TAIPEI, offset=480)
        stats = group_all(s.c)
        self.assertEqual((stats["home_periods"], stats["trips"]), (2, 1))
        members = [mid for vid, in s.c.execute("SELECT visit_id FROM trip_visits") for mid in _members(s.c, vid)]
        self.assertEqual(sorted(members), [outbound, last_away])
        self.assertFalse({before, after}.intersection(members))
        self.assertNotIn("Taipei", s.c.execute("SELECT name FROM trips").fetchone()[0])

    def build(self):
        s = Store()
        d0 = date(2025, 1, 1)
        for i in range(90):  # Jan-Mar: nights at home, except Feb 10-13 in Taipei
            day = d0 + timedelta(days=i)
            if date(2025, 2, 10) <= day <= date(2025, 2, 13):
                continue
            s.photo(f"{day} 23:00:00", HOME)
            s.photo(f"{day} 12:00:00", (HOME[0] + 0.01, HOME[1]))
        before = s.photo("2025-02-10 08:00:00", HOME)  # breakfast at home, then fly
        trip = [s.photo(f"2025-02-{d} {h}:00:00", TAIPEI, offset=480) for d in (10, 11, 12, 13) for h in (19, 23)]
        trip.append(s.photo("2025-02-14 10:00:00", TAIPEI, offset=480))
        after = s.photo("2025-02-14 20:00:00", HOME)  # back home that evening
        return s, before, trip, after

    def test_home_and_one_named_trip(self):
        s, before, trip, after = self.build()
        out = group_all(s.c)
        self.assertEqual(out["home_periods"], 1)
        hp = s.c.execute("SELECT started_on, ended_on, round(center_lat, 2) FROM home_periods").fetchone()
        self.assertEqual(tuple(hp), ("2025-01-01", "2025-03-31", HOME[0].__round__(2)))
        trips = s.c.execute("SELECT id, name, days, away_km FROM trips").fetchall()
        self.assertEqual(len(trips), 1)
        self.assertEqual(trips[0]["name"], "Taipei · Taiwan")
        self.assertEqual(trips[0]["days"], 5)
        self.assertGreater(trips[0]["away_km"], 1500)
        in_trip = sorted(m for (v,) in s.c.execute("SELECT visit_id FROM trip_visits") for m in _members(s.c, v))
        self.assertEqual(in_trip, sorted(trip))  # not the breakfast before, not the evening back home
        self.assertNotIn(before, in_trip)
        self.assertNotIn(after, in_trip)
        self.assertEqual(out["visits_in_trips"] + out["visits_at_home"], out["visits"])


if __name__ == "__main__":
    unittest.main()
