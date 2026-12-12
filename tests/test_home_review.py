"""Review private home estimates using only generated observations at city centers."""

from unittest import TestCase
from unittest.mock import patch

from crumbs import home, home_review, lodging, pipeline, trip_names
from test_group import HOME, Store, TAIPEI


class HomeReviewTests(TestCase):
    def setUp(self):
        self.store = s = Store()
        self.c = s.c
        self.addCleanup(self.c.close)
        for day in range(1, 14):
            s.photo(f"2025-01-{day:02d} 23:00:00", HOME)
        s.photo("2025-01-18 13:00:00", TAIPEI, offset=480)
        self.c.commit()
        pipeline.run(self.c, inference=False)
        self.first, = home_review.summary(self.c)["items"]

    def update(self, row, decision):
        return home_review.review(self.c, row["key"], row["revision"], decision)

    def test_exclusion_rebuilds_only_trips_and_reset_reuses_prior_title(self):
        c = self.c
        self.assertEqual(self.first["nights"], 13)
        self.assertEqual(self.first["area"], "Kyoto, Japan")
        title, = trip_names.titles(c).values()
        saved = trip_names.rename(c, title["trip_id"], title["key"], 0, "Weekend")
        before = dict(c.execute("SELECT * FROM revisions"))
        confirmed = self.update(self.first, "confirm")
        self.assertEqual(confirmed["rebuilt"], [])
        self.assertEqual(confirmed["items"][0]["decision"], "confirm")
        self.assertEqual(self.update(confirmed["items"][0], "confirm"), confirmed)
        with self.assertRaises(home_review.StalePeriod):
            self.update(self.first, "exclude")
        excluded = self.update(confirmed["items"][0], "exclude")
        self.assertEqual((excluded["active"], excluded["trips"]), (0, 0))
        self.assertEqual(excluded["rebuilt"], ["trips", "segments"])
        self.assertFalse(lodging.evidence(c)["has_home"])
        self.assertEqual(len(trip_names.detached(c, trip_names.titles(c))), 1)
        self.assertEqual(excluded["items"][0]["key"], self.first["key"])
        restored = self.update(excluded["items"][0], "clear")
        self.assertTrue(lodging.evidence(c)["has_home"])
        self.assertEqual((restored["active"], restored["trips"]), (1, 1))
        self.assertEqual(trip_names.titles(c)[saved["trip_id"]], saved)
        self.assertEqual(c.execute("SELECT count(*) FROM home_reviews").fetchone()[0], 3)
        after = dict(c.execute("SELECT * FROM revisions"))
        for name in ("media_items", "visits", "review_questions", "location_records", "stays", "trip_names"):
            self.assertEqual(before[name], after[name], name)
        self.assertEqual(pipeline.run(c, inference=False), {})

    def test_change_of_evidence_never_silently_inherits_exclusion(self):
        self.update(self.first, "exclude")
        self.store.photo("2025-01-20 23:00:00", HOME)
        self.c.commit()
        pending = home_review.summary(self.c)
        self.assertTrue(pending["stale"])
        with self.assertRaises(home_review.StalePeriod):
            self.update(pending["items"][0], "clear")
        pipeline.run(self.c, inference=False)
        report = home_review.summary(self.c)
        self.assertEqual((report["detached"], report["active"]), (1, 1))
        self.assertIsNone(report["items"][0]["decision"])
        self.assertNotEqual(report["items"][0]["key"], self.first["key"])

    def test_excluded_move_uses_previous_baseline(self):
        for i in range(2, 16):
            self.store.photo(f"2025-02-{i:02d} 23:00:00", TAIPEI, offset=480)
        self.c.commit()
        pipeline.run(self.c, inference=False)
        previous, moved = home_review.summary(self.c)["items"]
        self.assertEqual(home.active_index(self.c).at("2025-02-20")["key"], moved["key"])
        self.assertEqual(self.update(moved, "exclude")["active"], 1)
        self.assertEqual(home.active_index(self.c).at("2025-02-20")["key"], previous["key"])

    def test_failure_in_legs_rolls_back_the_answer_and_the_projection(self):
        c = self.c
        expected = home_review.summary(c)
        before = list(c.iterdump())
        with patch("crumbs.segments.build", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                self.update(self.first, "exclude")
        self.assertEqual(list(c.iterdump()), before)
        self.assertEqual(home_review.summary(c), expected)
        with self.assertRaises(ValueError):
            self.update(self.first, "invalid")
