"""Provider history must not leak a stop's own check-in back into its choices."""
import json
from unittest import TestCase

from crumbs import venue_history
from test_checkins import add, fixture


class HistoryTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.c.execute("UPDATE visits SET local_date=substr(started_at,1,10)")
        add(self.c, venue="synthetic-id")

    def earlier(self):
        visit = self.c.execute("SELECT * FROM visits WHERE id=1").fetchone()
        return venue_history.earlier(self.c, visit)

    def test_cutoff_location_and_latest_revision(self):
        # The camera stop starts at 03:00 UTC on the 24th.
        add(self.c, "past", when="2025-11-23 02:59:59", venue="synthetic-id")
        add(self.c, "cutoff", when="2025-11-23 03:00:00")
        add(self.c, "future", when="2026-04-01 01:00:00")
        add(self.c, "unset", when="2025-11-22 00:00:00")
        add(self.c, "revised", when="2025-11-22 00:00:00")
        add(self.c, "revised", when="2025-11-22 00:00:00", lat=36)
        self.c.execute("UPDATE checkin_observations SET offset_min=NULL WHERE external_id='unset'")
        self.assertEqual([p.row["venue_id"] for p in self.earlier()], ["synthetic-id"])
        before = self.c.total_changes
        report = venue_history.evaluate(self.c)
        self.assertEqual(self.c.total_changes, before)
        self.assertNotIn("synthetic-id", json.dumps(report))
        self.assertNotIn("Synthetic BBQ", json.dumps(report))
        self.assertEqual(report["food"]["references"], 1)
        self.assertEqual(report["food"]["directory"], 1)
        self.assertEqual(report["food"]["radius_m"]["25"], dict(
            choices=1, multiple=0, same=1, additional=0, nearest=1,
            most_dates=1, latest=1, one_photo_match=0, photo_same=0))
        self.c.execute("UPDATE visits SET local_date='2025-11-23' WHERE id=1")
        self.assertEqual(self.earlier(), [])
        self.c.execute("UPDATE visits SET local_date=NULL WHERE id=1")
        self.assertEqual(self.earlier(), [])

    def test_distinct_dates_and_unique_text(self):
        self.c.execute("DELETE FROM visit_place_candidates")
        for i, day in enumerate(("17", "18", "19")):
            add(self.c, f"target-{i}", "Synthetic Grill", f"2025-11-{day} 01:05:00", "synthetic-id", 35.012)
        for i in range(4):
            add(self.c, f"other-{i}", "Other", f"2025-11-20 0{i}:00:00")
        rows = venue_history.evaluate(self.c)["all"]["radius_m"]
        self.assertEqual(rows["25"]["same"], 0)
        self.assertEqual(rows["50"], dict(choices=1, multiple=1, same=1, additional=1, nearest=0,
                                          most_dates=1, latest=0, one_photo_match=1, photo_same=1))
        add(self.c, "third", "SYNTHETIC-GRILL", "2025-09-01 10:00:00", "third-id")
        rows = venue_history.evaluate(self.c)["all"]["radius_m"]
        self.assertEqual(rows["50"]["one_photo_match"], 0)
        self.assertEqual(rows["50"]["photo_same"], 0)

    def test_ambiguity_and_empty_report(self):
        add(self.c, "ambiguous", venue="other")
        report = venue_history.evaluate(self.c)
        self.assertEqual(report["ambiguous_visits"], 1)
        self.assertEqual(report["all"]["references"], 0)
        self.assertIs(type(report["all"]["radius_m"]["25"]["choices"]), int)

    def test_date_line_and_missing_coordinates(self):
        add(self.c, "past", when="2025-10-23 02:59:59")
        self.c.execute("UPDATE checkin_observations SET lon=179.9998")
        self.c.execute("UPDATE visits SET center_lon=-179.9998 WHERE id=1")
        self.assertEqual(len(self.earlier()), 1)
        self.c.execute("UPDATE visits SET center_lat=NULL WHERE id=1")
        self.assertEqual(self.earlier(), [])
