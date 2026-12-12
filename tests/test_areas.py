"""Offline search areas over synthetic visits at public city centers."""
from unittest import TestCase

from crumbs import areas
from crumbs.agent import Tools, _tool_specs
from crumbs.ask import ask
from test_checkins import fixture


class AreaTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def move(self, *centers):
        with self.c:
            self.c.executemany("UPDATE visits SET center_lat=?,center_lon=? WHERE id=?",
                               [(lat, lon, i) for i, (lat, lon) in enumerate(centers, 1)])

    def test_aliases_and_countries_across_tools(self):
        for name, ids in [("Japan", {1, 2}), ("JP", {1, 2}), ("京都", {1, 2}), ("台北", {3}),
                          ("Kyōto, Japan", {1, 2}), ("Taipei, Taiwan", {3})]:
            with self.subTest(name=name):
                self.assertEqual(areas.resolve(self.c, name)["visit_ids"], ids)
                self.assertEqual({r["visit_id"] for r in ask(self.c, f"What did I eat in {name}?")["results"]}, ids)
        self.assertIsNone(areas.resolve(self.c, "Kyoto, Taiwan"))
        self.assertEqual(Tools(self.c).search_dishes("grilled fish", city="京都")["total_found"], 1)
        self.assertEqual(Tools(self.c).search_dishes("grilled fish", city="Taiwan")["total_found"], 0)
        self.assertNotIn("Kyoto", str(_tool_specs(False)))
        self.assertEqual(ask(self.c, "Have I been to Japan in 2026?")["status"], "unknown")
        visits = ask(self.c, "Have I been to Japan in November 2025?")
        self.assertEqual(visits["evidence"]["visits"], [1, 2])
        self.assertEqual([r["visit_id"] for r in visits["results"]], [1, 2])
        self.assertIn("Japan (approximate area)", visits["answer"])

    def test_same_name_needs_a_qualifier_and_changed_centers_are_immediate(self):
        self.assertEqual(areas.resolve(self.c, "Kyoto")["visit_ids"], {1, 2})
        self.move((43.66, -70.25), (45.52, -122.68))
        self.assertIsNone(areas.resolve(self.c, "Kyoto"))
        with self.assertRaises(areas.AmbiguousArea):
            areas.resolve(self.c, "Portland, United States")
        r = ask(self.c, "What did I eat in Portland?")
        self.assertEqual(r["status"], "unknown")
        self.assertIn("region", r["answer"])
        self.assertIn("error", Tools(self.c).food_visits_in_city("Portland"))
        for q in ("Maine", "Portland, Maine", "Portland, Maine, USA"):
            self.assertEqual(areas.resolve(self.c, q)["visit_ids"], {1})
        self.assertEqual(ask(self.c, "What did I eat in Portland, Oregon?")["results"][0]["visit_id"], 2)
        self.assertEqual(ask(self.c, "What did I order at Synthetic Grill in Portland, Oregon?")["status"], "unknown")

    def test_distant_fixes_and_unknown_positions_leave_no_area(self):
        self.move((0, -140), (None, None), (None, None))
        self.assertEqual(areas.catalog(self.c), {})
        self.assertIn("cannot resolve", Tools(self.c).food_visits_in_city("Nonexistent")["error"])

    def test_multiword_and_venue_names(self):
        self.move((40.713, -74.006), (48.857, 2.352))
        self.assertEqual(ask(self.c, "Where did I eat grilled fish in New York City?")["evidence"]["visits"], [1])
        self.assertEqual(ask(self.c, "What did I eat in Paris in November 2025?")["evidence"]["visits"], [2])
        self.c.execute("UPDATE places SET name='Paris Grill' WHERE id=1")
        self.assertEqual(ask(self.c, "What did I order at Paris Grill?")["evidence"]["visits"], [1])
        self.assertEqual(ask(self.c, "What did I order at Paris Grill in Paris?")["status"], "unknown")
