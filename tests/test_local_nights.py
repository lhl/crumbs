"""Known UTC instants through offset transitions, using synthetic observations."""

from datetime import datetime
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from crumbs import home, locations, lodging
from crumbs.timeutil import overnight_instants, utc_ms, utc_naive
from test_time import _new


class LocalNightTests(TestCase):
    def setUp(self):
        self.c = _new()
        self.addCleanup(self.c.close)

    def track(self, *times):
        with self.c:
            self.c.executemany(
                "INSERT INTO location_records(source,recorded_at,ts_ms,lat,lon,import_id) "
                "VALUES ('synthetic',?,?,40.71,-74,1)", [(t, utc_ms(t)) for t in times])

    def test_utc_track_uses_the_offset_at_the_instant(self):
        self.track("2025-03-09 06:10:00", "2025-03-09 07:10:00")
        with patch("crumbs.tz.zone_at", return_value="America/New_York"):
            local = sorted(t.strftime("%H:%M") for t, _, _ in home.observations(self.c))
            self.assertEqual(local, ["01:10", "03:10"])
            locations.derive_stays(self.c)
        stay = self.c.execute("SELECT * FROM stays").fetchone()
        self.assertEqual(stay["started_local"], "2025-03-09 01:10:00")
        self.assertEqual(stay["ended_local"], "2025-03-09 03:10:00")
        self.assertTrue(stay["overnight"])
        self.assertEqual(list(lodging._overnights(stay)), [("2025-03-08", datetime(2025, 3, 9, 7))])

    def test_unknown_zone_preserves_only_the_observed_utc_window(self):
        self.track("2025-01-02 02:30:00", "2025-01-02 03:30:00")
        with patch("crumbs.tz.zone_at", return_value=None):
            self.assertFalse(home.observations(self.c))
            locations.derive_stays(self.c)
        stay = self.c.execute("SELECT * FROM stays").fetchone()
        self.assertEqual(stay["started_at"], "2025-01-02 02:30:00")
        self.assertIsNone(stay["started_local"])
        self.assertIsNone(stay["ended_local"])
        self.assertFalse(stay["overnight"])

    def test_skipped_and_repeated_three_oclock(self):
        def nights(a, b):
            zone = ZoneInfo("Europe/Helsinki")
            return list(overnight_instants(utc_naive(a).astimezone(zone), utc_naive(b).astimezone(zone)))

        self.assertEqual(nights("2025-03-30 00:30", "2025-03-30 01:30"), [])
        self.assertEqual(nights("2025-10-25 23:40", "2025-10-26 01:20"),
                         [("2025-10-25", datetime(2025, 10, 26, 0))])
        self.assertEqual(nights("2025-10-26 00:40", "2025-10-26 01:20"),
                         [("2025-10-25", datetime(2025, 10, 26, 1))])
