"""Exact time gaps, local calendar changes and the basis of every dish."""
from unittest import TestCase

from crumbs import ask, group, history, moments
from test_group import Store


class MomentTests(TestCase):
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
