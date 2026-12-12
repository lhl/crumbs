"""Local meal periods from visible dishes only, using synthetic evidence."""
import json
from unittest import TestCase

from crumbs import agent, ask, group, history, meals, moments
from test_checkins import fixture
from test_group import Store


class MealTests(TestCase):
    def setUp(self):
        self.s = Store()
        self.c = self.s.c
        self.addCleanup(self.c.close)

    def add(self, local, dish, *, category="food", kinds=(), basis="seen", unknown=False):
        mid = self.s.photo(local, offset=345)
        self.c.execute("INSERT INTO classifications(media_id,model,checkpoint,labels_json) "
                       "VALUES (?,'muse-glimmer-30b','test',?)",
                       (mid, json.dumps({"category": category, "evidence_types": kinds})))
        self.c.execute("INSERT INTO extractions(media_id,model,checkpoint,data_json) "
                       "VALUES (?,'muse-glimmer-30b','test',?)",
                       (mid, json.dumps({"dish_candidates": [{"name": dish, "basis": basis}],
                                         "cannot_determine": unknown})))
        return mid

    def test_periods_have_abstention_gaps_and_use_local_clocks(self):
        expected = (("04:59", None), ("05:00", "breakfast"), ("10:59", "breakfast"), ("11:00", "lunch"),
                    ("14:59", "lunch"), ("15:00", None), ("16:59", None), ("17:00", "dinner"),
                    ("21:59", "dinner"), ("22:00", None))
        for i, (clock, _) in enumerate(expected, 1):
            self.add(f"2025-03-{i:02d} {clock}:00", "rice bowl")
        group.group_all(self.c)
        before = meals.report(self.c)
        self.assertEqual(before, {"suggested": {"breakfast": 2, "lunch": 2, "dinner": 2},
                                  "food_moments": 10, "unknown": 4})
        moments.build(self.c)
        self.assertEqual(meals.report(self.c), before)
        for i, (_, kind) in enumerate(expected, 1):
            result = meals.report(self.c, f"2025-03-{i:02d}")["possibilities"]
            self.assertEqual(result[0]["kind"] if result else None, kind)

    def test_documents_unknowns_and_nonfood_are_never_enough(self):
        for kwargs in ({"kinds": ["dish", "receipt"]}, {"kinds": ["document"]}, {"kinds": ["menu"]},
                       {"basis": "read_on_receipt"}, {"basis": "read_on_menu"}, {"basis": None},
                       {"unknown": True}, {"category": "sightseeing"}):
            self.add("2025-04-03 13:00:00", "noodles", **kwargs)
        for dish in ("Food", "", "123", "?"):
            self.add("2025-04-03 13:01:00", dish)
        group.group_all(self.c)
        self.assertEqual(meals.report(self.c)["unknown"], 1)

    def test_mixed_hours_and_named_drinks_and_snacks(self):
        self.add("2025-03-01 10:54:00", "eggs")
        self.add("2025-03-01 11:00:00", "rice")
        self.add("2025-03-02 12:00:00", "A cup of green tea")
        self.add("2025-03-02 12:03:00", "コーヒー")
        self.add("2025-03-03 20:00:00", "iced coffee")
        self.add("2025-03-03 20:05:00", "shaved ice")
        self.add("2025-03-04 18:00:00", "tea smoked duck")
        group.group_all(self.c)
        self.assertEqual(meals.report(self.c), {"suggested": {"snack": 1, "drinks": 1, "dinner": 1},
                                              "food_moments": 4, "unknown": 1})

    def test_use_visible_photo_time_and_keep_source_links(self):
        self.add("2025-03-01 10:55:00", "Tea", basis="read_on_menu")
        dish = self.add("2025-03-01 11:05:00", "Noodles", kinds=["dish"])
        group.group_all(self.c)
        ex = ask._latest_extractions(self.c)
        m, = moments.visit_moments(self.c, 1, ex)
        self.assertEqual(m["meal_hint"]["media"], [dish])
        self.assertEqual(m["meal_hint"]["start"], "11:05")
        self.assertEqual(moments.moment_line(m)["possible_meal"]["kind"], "lunch")
        stop = history.read(self.c, {"visit": ["1"]})["stops"][0]
        self.assertEqual(stop["evidence"]["moments"][0]["meal_hint"], m["meal_hint"])
        self.assertIsNone(stop["place"]["name"])
        self.assertEqual(meals.report(self.c, "2025-02-28")["possibilities"], [])

    def test_ask_only_uses_the_requested_moment_and_visible_items(self):
        self.add("2025-04-01 14:58:00", "noodles")
        self.add("2025-04-01 15:01:00", "rice", basis="read_on_menu")
        self.add("2025-04-01 15:29:00", "ice cream")
        self.assertEqual(group.group_all(self.c)["visits"], 1)
        result = ask.ask(self.c, "What did I have for lunch on 2025-04-01?")
        card, = result["results"]
        self.assertEqual(card["media"], [1])
        self.assertIn("noodles [seen]", result["answer"])
        self.assertNotIn("rice", result["answer"])
        for question in ("Did I have rice for lunch?", "What did I eat for lunch on 2025-04-02?",
                         "Where did I have ice cream for lunch?", "Lunch on 2025-02-29?"):
            self.assertEqual(ask.ask(self.c, question)["status"], "unknown")
        self.assertEqual(ask.ask(self.c, "Where did I have a snack in 2025-04?")["evidence"]["media"], [3])
        self.assertIsNone(meals.query("what about breakfast burritos"))

    def test_area_and_date_filter_work_in_agent_and_local_search(self):
        c = fixture()
        self.addCleanup(c.close)
        tools = agent.Tools(c)
        options = {"meal": "lunch", "terms": "", "city": "Kyoto", "month": "2025-11-24"}
        summary, = tools.call("search_dishes", options)["visits"]
        self.assertEqual(summary["dishes"], ["grilled fish (seen)"])
        self.assertIn("Possible lunch", summary["moment"])
        for partial in ({"month": "2025-11-25"}, {"city": "Taipei"}, {"meal": "dinner"}, {"terms": "miso soup"}):
            self.assertFalse(tools.call("search_dishes", options | partial)["visits"])
        for partial in ({"month": "2025-02-29"}, {"meal": "other"}, {"terms": {}}):
            self.assertIn("error", tools.call("search_dishes", options | partial))
        page = ask.ask(c, "Where did I have grilled fish for lunch in Kyoto on 2025-11-24?")
        self.assertEqual(page["evidence"]["media"], [1])
        self.assertEqual(ask.ask(c, "Where did I have grilled fish for lunch in Taipei?")["status"], "unknown")
        self.assertEqual(ask.calendar_window("2024-02"), ("2024-02-01", "2024-02-29"))
