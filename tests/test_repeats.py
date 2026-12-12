"""Synthetic stop pairs with separate GPS and visual winners."""
import json
from unittest import TestCase

from crumbs import repeats
from test_checkins import fixture, add
from test_similarity import put


class RepeatTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.c.execute("""UPDATE visits SET local_date=substr(started_at,1,10), center_lon=135.7681,
            center_lat=CASE id WHEN 1 THEN 35.0110 WHEN 2 THEN 35.0115 ELSE 35.0116 END""")
        for key, when, venue in [("a", "2025-11-24", "synthetic-1"), ("b", "2025-11-25", "synthetic-2"),
                                 ("c", "2026-01-20", "synthetic-1")]:
            add(self.c, key, "Synthetic venue", when + " 03:00:00", venue)
        put(self.c, 1, 3, 4)
        put(self.c, 2, -4, 3)
        put(self.c, 3, 3, 4)

    def test_prior_only_distinct_venues_and_same_evaluable_pairs(self):
        changes = self.c.total_changes
        report = repeats.evaluate(self.c)
        self.assertEqual(self.c.total_changes, changes)
        self.assertNotIn("synthetic-1", json.dumps(report))
        self.assertEqual((report["references"], report["nearby_pairs"], report["nearby_same"]), (3, 3, 1))
        self.assertEqual(report["scored"], {"pairs": 3, "same": 1, "agreement": 0.3333, "recall": 1})
        self.assertEqual(report["minimum_cosine"]["0.98"], {"pairs": 1, "same": 1, "agreement": 1, "recall": 1})
        self.assertEqual(report["top1"]["all"], {"queries": 2, "repeat_available": 1, "gps_same": 0,
                                                 "visual_same": 1, "gps_only": 0, "visual_only": 1})
        self.assertEqual(report["top1"]["repeat_with_alternative"]["queries"], 1)
        put(self.c, 3, -4, 3)
        self.c.execute("UPDATE visits SET center_lat=35.0110 WHERE id=3")
        report = repeats.evaluate(self.c)
        self.assertEqual(report["top1"]["all"]["gps_only"], 1)
        self.assertEqual(report["minimum_cosine"]["0.98"]["agreement"], 0)

    def test_incompatible_vectors_and_no_denominators(self):
        put(self.c, 1, 1, 0, 1)
        put(self.c, 2, 0, 0)
        put(self.c, 2, 3, 4, model="other")
        report = repeats.evaluate(self.c)
        self.assertEqual(report["nearby_same"], 1)
        self.assertEqual(report["scored"], {"pairs": 0, "same": 0, "agreement": None, "recall": None})
        self.assertEqual(report["top1"]["all"]["queries"], 0)

    def test_date_radius_and_ambiguity_exclusions(self):
        self.c.execute("UPDATE visits SET local_date='2025-11-24' WHERE id=2")
        self.assertEqual(repeats.evaluate(self.c)["nearby_pairs"], 2)
        self.c.execute("UPDATE visits SET center_lat=35.0129 WHERE id=3")
        report = repeats.evaluate(self.c)
        self.assertEqual(report["references"], 3)
        self.assertEqual(report["nearby_pairs"], 0)
        self.c.execute("UPDATE visits SET center_lat=35.0116 WHERE id=3")
        add(self.c, "ambiguous", "Other", "2026-01-20 03:02:00", "synthetic-3")
        report = repeats.evaluate(self.c)
        self.assertEqual(report["ambiguous_visits"], 1)
        self.assertEqual(report["nearby_pairs"], 0)

    def test_best_pair_of_many_and_tie_break(self):
        self.c.execute("""INSERT INTO media_items(id,content_hash,source_path,rel_path,import_id)
                          VALUES(4,'extra','fixture','synthetic.jpg',1)""")
        self.c.execute("INSERT INTO visit_media VALUES(1,4)")
        put(self.c, 4, -4, 3)
        put(self.c, 3, -4, 3)
        report = repeats.evaluate(self.c)
        self.assertEqual(report["minimum_cosine"]["0.98"]["same"], 1)
        self.assertEqual(report["top1"]["all"]["visual_same"], 0)
