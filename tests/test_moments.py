"""Exact time gaps, local calendar changes and the basis of every dish."""
from unittest import TestCase
from unittest.mock import patch

from crumbs import ask, group, history, moments
from test_group import Store


class MomentTests(TestCase):
    def test_unrelated_text_and_hidden_dishes_do_not_taint_the_whole_stop(self):
        self.s.photo("2025-06-02 12:00:00")
        self.s.photo("2025-06-02 12:03:00")
        group.group_all(self.c)
        ex = {1: {"visible_text": "Menu", "dish_candidates": [{"name": str(i), "basis": "read_on_menu"} for i in range(7)]},
              2: {"cannot_determine": True, "visible_text": "Unclear", "dish_candidates": [{"name": "Tea", "basis": "seen"}]}}
        self.assertNotIn("uncertain_reading", ask.visit_card(self.c, 1, ex))
        self.assertTrue(ask.visit_card(self.c, 1, ex, matched_media=[2])["uncertain_reading"])
        self.assertTrue(ask.visit_card(self.c, 1, ex, match=["tea"])["uncertain_reading"])
        moment, = moments.visit_moments(self.c, 1, ex)
        self.assertTrue(moments.moment_line(moment)["uncertain_reading"])
        ex[2]["visible_text"] = ""
        moment, = moments.visit_moments(self.c, 1, ex)
        self.assertNotIn("uncertain_reading", moments.moment_line(moment))
        self.assertNotIn("uncertain_reading", moments.moment_card(self.c, ex, 1))
        self.assertTrue(moments.moment_card(self.c, ex, 2)["uncertain_reading"])

    def setUp(self):
        self.s = Store()
        self.c = self.s.c
        self.addCleanup(self.c.close)

    def test_gap_boundary_and_midnight_do_not_move_a_photo_to_yesterday(self):
        for local in ("2025-02-28 23:39:59", "2025-02-28 23:59:59", "2025-03-01 00:00:05",
                      "2025-03-01 00:20:06"):
            self.s.photo(local)
        self.assertEqual(group.group_all(self.c)["visits"], 1)
        parts = moments.visit_moments(self.c, 1, {})
        self.assertEqual([p["media"] for p in parts], [[1, 2], [3], [4]])
        self.assertEqual(parts[1]["date"], "2025-03-01")
        self.assertEqual(moments.day_visits(self.c, "2025-03-01"), [1])
        card = moments.moment_card(self.c, {}, 3)
        assert card
        self.assertEqual(card["date"], "2025-03-01")
        self.assertEqual(moments.day_visits(self.c, "2025-03-02"), [])

    def test_fall_back_uses_elapsed_order_and_separate_local_clock_runs(self):
        self.s.photo("2025-11-02 01:55:00", offset=-240)
        self.s.photo("2025-11-02 01:02:00", offset=-300)
        self.s.photo("2025-11-02 01:03:00", offset=-300)
        self.assertEqual(group.group_all(self.c)["visits"], 1)
        detail = history.read(self.c, {"visit": ["1"]})["stops"][0]["evidence"]
        self.assertEqual([p["id"] for p in detail["photos"]], [1, 2, 3])
        self.assertEqual(ask._visit_media(self.c, 1), [1, 2, 3])
        self.assertEqual([(p["offset_min"], p["media"]) for p in detail["moments"]],
                         [(-240, [1]), (-300, [2, 3])])

    def test_single_stop_keeps_untimed_photos_without_scanning_unrelated_times(self):
        self.s.photo("2025-03-01 11:30:00")
        self.s.photo("2025-03-01 11:25:00")
        group.group_all(self.c)
        untimed = self.s.photo(None)
        self.c.execute("INSERT INTO visit_media VALUES (1,?)", (untimed,))
        for _ in range(1000):
            self.s.photo("2025-03-02 11:00:00")
        # A full materialization of current_media_time would exceed this by
        # several times. Count VM instructions rather than timing the host.
        self.c.set_progress_handler(lambda: 1, 10000)
        try:
            self.assertEqual(ask._visit_media(self.c, 1), [untimed, 2, 1])
            photos = history._inspect(self.c, 1, {})["photos"]
            self.assertEqual([p["id"] for p in photos], [untimed, 2, 1])
            self.assertIsNone(photos[0]["offset_min"])
        finally:
            self.c.set_progress_handler(None, 0)

    def test_snapshot_agrees_with_direct_partition_and_invalidates_on_edits(self):
        for clock in ("12:00:00", "12:19:00", "12:43:00"):
            self.s.photo("2025-05-01 " + clock)
        group.group_all(self.c)
        expected = moments.visit_moments(self.c, 1, {})
        self.assertEqual(moments.build(self.c), {"moments": 2, "photos": 3})
        with patch.object(moments, "split", side_effect=AssertionError("unexpected recomputation")):
            self.assertEqual(moments.visit_moments(self.c, 1, {}), expected)
        self.c.execute("DELETE FROM moment_media WHERE media_id=1")
        self.assertFalse(self.c.execute("SELECT 1 FROM current_moments").fetchone())
        self.assertEqual(moments.visit_moments(self.c, 1, {}), expected)
        moments.build(self.c)
        self.c.execute("UPDATE media_items SET captured_local='2025-05-01 12:28:00' WHERE id=3")
        self.assertFalse(self.c.execute("SELECT 1 FROM current_moments").fetchone())
        self.assertEqual(moments.visit_moments(self.c, 1, {})[0]["media"], [1, 2, 3])
        self.assertEqual(moments.build(self.c)["moments"], 1)
        group.group_all(self.c)
        self.assertFalse(self.c.execute("SELECT 1 FROM current_moments").fetchone())

    def test_interrupted_rebuild_keeps_the_last_complete_snapshot(self):
        self.s.photo("2025-11-02 10:12:00")
        self.s.photo("2025-11-02 10:36:00")
        group.group_all(self.c)
        moments.build(self.c)
        current = list(self.c.execute("SELECT * FROM current_moments"))
        first = next(moments.split(self.c))

        def partial(conn):
            yield first
            raise RuntimeError("interrupted")

        with patch.object(moments, "split", partial), self.assertRaises(RuntimeError):
            moments.build(self.c)
        self.assertEqual(list(self.c.execute("SELECT * FROM current_moments")), current)
        self.assertEqual(self.c.execute("SELECT count(*) FROM moment_media").fetchone()[0], 2)

    def test_menu_receipt_and_seen_are_distinct_even_for_one_dish(self):
        self.s.photo("2025-06-02 12:00:00")
        self.s.photo("2025-06-02 12:03:00")
        self.c.executemany("INSERT INTO classifications(media_id,model,checkpoint,labels_json) "
                           "VALUES (?,'muse-glimmer-30b','synth','{\"category\":\"food\"}')", [(1,), (2,)])
        group.group_all(self.c)
        ex = {1: {"dish_candidates": [{"name": "Tea", "basis": "read_on_menu"}, {"name": "Bread"}]},
              2: {"dish_candidates": [{"name": "tea", "basis": "read_on_receipt"}, {"name": "TEA", "basis": "seen"},
                                      {"name": "tea", "basis": "visible"}]}}
        moment, = moments.visit_moments(self.c, 1, ex)
        for result in (moment, ask.visit_card(self.c, 1, ex), moments.moment_card(self.c, ex, 1)):
            assert result
            self.assertEqual([d["basis"] for d in result["dishes"]], ["menu", "unknown", "receipt", "seen"])
        self.assertEqual(moment["photo_id"], 2)
        self.assertIn("Tea (menu, receipt, seen)", moments.moment_line(moment)["dishes"])
