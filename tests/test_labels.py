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
                                "evidence": [], "place": "", "visible_name": None, "evidence_complete": False})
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

    def test_visible_name_is_distinct_from_memory_and_resets(self):
        first = labels.save(self.c, 1, {"revision": 0, "category": "food", "visible_name": "Synthetic GRILL",
                                        "place": "Remembered Place"}, method="viewer")
        labels.save(self.c, 2, {"revision": 0, "category": "trip", "visible_name": ""}, method="sample")
        labels.save(self.c, 3, {"revision": 0, "category": "food", "place": "Known"})
        result = score.score_all(self.c)
        self.assertEqual(result["visible_names"]["labeled"], 2)
        self.assertEqual(result["visible_names"]["name_hits"], 1)
        self.assertEqual(result["visible_names"]["transcribed"], 0)
        self.assertEqual(result["visible_names"]["spurious_names"], 1)
        self.assertEqual(result["by_method"]["sample"]["visible_names"]["absent"], 1)
        self.assertEqual(labels.read(self.c, 2)["visible_name"], "")
        labels.save(self.c, 1, {**first, "visible_name": None}, method="viewer")
        self.assertNotIn("visible_name", score.latest_labels(self.c)[1])
        self.assertEqual(labels.read(self.c, 1)["place"], "Remembered Place")
        self.assertEqual(score.score_all(self.c)["visible_names"]["labeled"], 1)
        for invalid in ("?", "  ", 1, ["name"]):
            with self.assertRaises(ValueError):
                labels.save(self.c, 1, {**labels.read(self.c, 1), "visible_name": invalid})

    def test_partial_evidence_never_supplies_unmarked_negatives(self):
        c = self.c
        with c:
            c.execute("""UPDATE classifications SET labels_json='{"category":"food","evidence_types":["dish","menu"],
                         "evidence_probs":{"dish":0.9,"menu":0.7}}'""")
        labels.save(c, 1, {"revision": 0, "category": "food", "evidence": ["dish"]}, method="sample")
        first = score.score_all(c)["evidence"]
        self.assertEqual((first["positives"], first["found"], first["complete_media"]), (1, 1, 0))
        self.assertIsNone(first["precision"])
        self.assertNotIn("probability", first["per_label"]["dish"])
        self.assertNotIn("menu", first["per_label"])
        saved = labels.save(c, 2, {"revision": 0, "category": "food", "evidence": ["dish", "sign"],
                                   "evidence_complete": True}, method="viewer")
        empty = labels.save(c, 3, {"revision": 0, "category": "other", "evidence_complete": True}, method="sample")
        self.assertTrue(empty["evidence_complete"])
        measured = score.score_all(c)
        report = measured["evidence"]
        self.assertEqual((report["labeled_media"], report["complete_media"]), (3, 2))
        self.assertEqual((report["found"], report["positives"]), (2, 3))
        self.assertEqual((report["precision"], report["recall"]), (.25, .667))
        self.assertEqual(report["per_label"]["dish"]["probability"]["brier"], .41)
        self.assertEqual(report["per_label"]["menu"]["probability"]["brier"], .49)
        self.assertEqual(measured["by_method"]["viewer"]["evidence"]["precision"], .5)
        self.assertEqual(measured["by_method"]["sample"]["evidence"]["precision"], 0)
        labels.save(c, 2, {**saved, "evidence_complete": False}, method="viewer")
        self.assertFalse(labels.read(c, 2)["evidence_complete"])
        self.assertEqual(score.score_all(c)["evidence"]["complete_media"], 1)
        self.assertNotIn("evidence_reviewed", score.latest_labels(c)[2])
        with self.assertRaises(ValueError):
            labels.save(c, 3, {**empty, "evidence_complete": 1})

    def test_missing_evidence_is_counted_separately(self):
        c = self.c
        with c:
            c.execute("DELETE FROM classifications WHERE media_id=1")
        labels.save(c, 1, {"revision": 0, "category": "other", "evidence": ["menu"], "evidence_complete": True})
        result = score.score_all(c)["evidence"]
        self.assertIsNone(result["precision"])
        self.assertEqual(result["recall"], 0)
        self.assertEqual(result["missing_on_positive"], 1)
        self.assertFalse(any(result["reviewed_confusion"].values()))

    def test_missing_reads_get_no_abstention_credit(self):
        readings = score.name_readings({1: "", 2: "", 3: "ＮＡＭＥ"}, {1: {}, 3: {"visible_text": "name"}})
        self.assertEqual(readings["missing"], 1)
        self.assertEqual(readings["correct_abstentions"], 1)
        self.assertEqual(readings["abstention_recall"], .5)
        self.assertEqual(readings["name_recall"], 0)
        self.assertEqual(readings["transcription_recall"], 1)
        self.assertEqual(readings["balanced_recall"], .25)
        text = score.name_readings({1: "bar", 2: "麺屋"}, {1: {"visible_text": "barge"}, 2: {"visible_text": "麺屋本店"}})
        self.assertEqual(text["transcribed"], 1)
        self.assertIsNone(text["balanced_recall"])
