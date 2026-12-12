"""Compare proxy coverage without feeding venue identities into lookup."""
import json
from unittest import TestCase

from crumbs import checkins, directory
from test_checkins import add, fixture
from test_place_links import attribute, source


class DirectoryTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def insert(self, sector, pid, *, name="Example", alias=None, lat=35.0116):
        self.c.execute("""INSERT INTO places(id,name,external_id,source,sector,lat,lon,names_json)
                           VALUES (?,?,?,'example',?,?,135.7681,?)""",
                       (pid, name, f"omit-ext-{pid}", sector, lat, json.dumps([alias] if alias else [])))

    def test_empty_and_ambiguous_cases(self):
        self.assertEqual(directory.evaluate(self.c)["all"]["references"], 0)
        add(self.c)
        add(self.c, key="other", venue="other")
        result = directory.evaluate(self.c)
        self.assertEqual(result["ambiguous_visits"], 1)
        self.assertEqual(result["all"]["sectors"]["any"]["available"], 0)
        self.assertEqual(directory.nearby(self.c, None, None), [])
        with self.assertRaises(ValueError):
            directory.nearby(self.c, 35, 135, "other")

    def test_non_food_against_separate_reference(self):
        self.insert("attraction", 2, alias="Tea Museum")
        self.insert("shop", 3, name="Tea Museum", lat=35.012)
        self.insert("lodging", 4, name="Tea Museum", lat=35.0127)
        self.insert("transport", 5, name="Tea Museum", lat=35.020)
        add(self.c, name="Tea Museum", venue="omit-location")
        with self.c:
            self.c.execute("""UPDATE classifications SET labels_json='{"category":"other"}'""")
        attribute(self.c, source("omit-location"), pid=2)
        before = self.c.total_changes
        result = directory.evaluate(self.c)
        self.assertEqual(self.c.total_changes, before)
        self.assertNotIn("omit-", str(result))
        self.assertNotIn("Tea Museum", str(result))
        self.assertEqual(result["all"], result["no_food_photo"])
        self.assertEqual(result["food_photo"]["references"], 0)
        report = result["all"]
        self.assertEqual(report["references"], 1)
        self.assertEqual(report["existing_strict"], 0)
        stats = report["sectors"]
        for key in ("available", "several", "nearest", "strict", "multiple_strict", "first_page", "additional",
                    "shared_id", "strict_with_shared_id"):
            self.assertEqual(stats["non_food"][key], 1)
        self.assertEqual(stats["shop"]["shared_id"], 0)
        self.assertEqual(stats["shop"]["strict"], 1)
        self.assertEqual((stats["lodging"]["available"], stats["lodging"]["strict"]), (1, 0))
        self.assertEqual(stats["transport"]["available"], 0)
        self.assertEqual(stats["food"]["strict"], 0)

    def test_sector_order_no_automatic_credit_for_shared_ids_or_existing_hits(self):
        add(self.c)
        add(self.c, key="other", name="Fictional Garden", when="2025-11-25 03:15:00", venue="b")
        for i in range(directory.PAGE + 1):
            self.insert("shop", i + 2)
        self.insert("attraction", 99, name="Fictional Garden", lat=35.0122)
        attribute(self.c, source("b"), pid=3)
        before = checkins.evaluate(self.c)
        report = directory.evaluate(self.c)["food_photo"]
        self.assertEqual(before, checkins.evaluate(self.c))
        self.assertEqual((report["references"], report["existing_strict"]), (2, 1))
        stats = report["sectors"]
        self.assertEqual(stats["any"]["strict"], 2)
        self.assertEqual(stats["any"]["additional"], 1)
        self.assertEqual(stats["any"]["first_page"], 1)
        self.assertEqual(stats["non_food"]["first_page"], 0)
        self.assertEqual(stats["shop"]["shared_id"], 1)
        self.assertEqual(stats["shop"]["strict"], 0)
        self.assertEqual(stats["attraction"]["first_page"], 1)
        self.assertEqual(stats["food"]["nearest"], 1)
        self.assertEqual(stats["food"]["additional"], 0)
