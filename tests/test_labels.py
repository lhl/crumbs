"""The web sample hides predictions and keeps collection methods distinct."""

from unittest import TestCase

from crumbs import labels, score
from test_checkins import fixture


class LabelTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def test_sample_follows_content_order_and_skips_labeled(self):
        c = self.c
        with c:
            c.execute("UPDATE media_items SET content_hash='000' WHERE id=3")
            c.execute("UPDATE classifications SET labels_json='{}' WHERE media_id=3")
        item = labels.form(c, None)["item"]
        self.assertEqual(item, {"media_id": 3, "revision": 0, "category": None, "dishes": [],
                                "evidence": [], "place": ""})
        self.assertEqual(labels.form(c, None, 3)["item"]["media_id"], 1)
        self.assertIsNone(labels.form(c, None, 2)["item"])
        with self.assertRaises(LookupError):
            labels.form(c, None, 12)
        labels.save(c, 3, {"revision": 0, "category": "other"}, method="sample")
        self.assertEqual(labels.form(c, None)["item"]["media_id"], 1)

    def test_latest_pass_owns_the_method_and_confidence_bins_exclude_abstentions(self):
        c = self.c
        with c:
            c.execute("""UPDATE classifications SET labels_json='{"category":"food","confidence":"high"}' """)
            c.execute("""UPDATE classifications SET labels_json='{"category":"unknown","confidence":"low"}'
                         WHERE media_id=3""")
        for mid, category in enumerate(["food", "trip", "other"], 1):
            labels.save(c, mid, {"revision": 0, "category": category}, method="sample")
        measured = score.score_all(c)["by_method"]["sample"]
        self.assertEqual(measured["confidence"], {"high": {"decided": 2, "accuracy": .5}})
        self.assertEqual(measured["abstentions_on_labeled"], 1)
        self.assertEqual(score.compare_models(c)["sample"], 3)
        previous = labels.read(c, 2)
        with self.assertRaises(ValueError):
            labels.save(c, 2, previous, method="sample")
        labels.save(c, 2, previous, method="viewer")
        self.assertEqual(score.score_all(c)["by_method"]["viewer"]["labeled"], 1)
        out = score.compare_models(c)
        self.assertEqual((out["sample"], out["sample_food"]), (2, 1))
        self.assertEqual(out["runs"][0]["sample"]["food"]["fp"], 0)
