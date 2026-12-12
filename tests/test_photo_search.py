"""Owner-only search, synthetic documents and camera records."""
import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import descriptions, history, photo_search, pipeline
from test_checkins import fixture
from test_descriptions import TRAIN


class PhotoSearchTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.search = photo_search.PhotoSearch()
        self.c.execute("UPDATE media_items SET source_path='omit'")

    def query(self, q="", scope="all", offset=0):
        return self.search.read(self.c, {"q": [q], "scope": [scope], "offset": [str(offset)]})

    def save(self, mid, record):
        with self.c:
            run = self.c.execute("INSERT INTO runs(stage,created_by) VALUES ('describe','test')").lastrowid
            self.c.execute("""INSERT INTO photo_descriptions(media_id,model,checkpoint,created_by,data_json,run_id)
                              VALUES (?,?,?,?,?,?)""", (mid, *descriptions.active_key(), json.dumps(record), run))

    def test_active_captions_cues_and_food_evidence_can_be_combined(self):
        self.assertEqual(self.query("train")["total"], 0)
        self.save(1, TRAIN)
        page = self.query("ＦＩＳＨ   train 2025")
        item, = page["items"]
        self.assertEqual(item["media_id"], 1)
        self.assertEqual(item["caption"], TRAIN["caption"])
        self.assertIn({"field": "visible dish", "value": "grilled fish"}, item["snippets"])
        self.assertNotIn("omit", json.dumps(page))
        self.assertNotIn("gps_lat", item)
        self.assertEqual(self.query("EX 42", "privacy")["total"], 1)
        self.assertEqual(self.query("soup", "caption")["total"], 1)
        self.assertEqual(pipeline.status(self.c)["counts"]["captions"], 1)
        self.assertEqual(history.read(self.c, {"visit": ["1"]})["stops"][0]["evidence"]["photos"][0]
                         ["description"]["data"], TRAIN)
        with patch.object(descriptions, "active_key", return_value=("different", "other", "version")):
            self.assertEqual(self.query("train")["total"], 0)
            self.assertEqual(pipeline.status(self.c)["counts"]["descriptions"], 0)
        self.c.execute("UPDATE photo_descriptions SET data_json='{}'")
        self.assertEqual(self.query("train")["total"], 0)

    def test_current_inputs_refresh_and_cache_does_not_cross_stores(self):
        other = fixture()
        self.addCleanup(other.close)
        self.assertEqual(self.query("tea")["total"], 1)
        data = json.dumps({"visible_text": "NEW 新幹線"})
        self.c.execute("UPDATE extractions SET data_json=? WHERE media_id=2", (data,))
        other.execute("UPDATE extractions SET data_json='{}' WHERE media_id=2")
        other.execute("UPDATE media_items SET source_path='omit'")
        self.assertEqual(self.query("tea")["total"], 0)
        self.assertEqual(self.query("新幹線", "text")["total"], 1)
        self.assertEqual(self.search.read(other, {"q": ["新幹線"]})["total"], 0)
        self.c.execute("DELETE FROM visit_media WHERE media_id=2")
        self.assertEqual(self.query(scope="ungrouped")["items"][0]["media_id"], 2)
        self.c.execute("UPDATE classifications SET labels_json='{}'")
        self.assertEqual(self.query("food")["total"], 0)

    def test_day_only_and_unknown_are_searchable_without_an_invented_clock(self):
        self.c.execute("UPDATE media_items SET captured_local=NULL WHERE id=3")
        self.c.execute("UPDATE media_items SET captured_local='2015-01-01 00:00:00',captured_precision='day' WHERE id=2")
        self.assertEqual(self.query("2015")["items"][0]["captured_local"], "2015-01-01")
        self.assertEqual(self.query("00:00")["total"], 0)
        self.assertEqual(self.query(scope="undated")["items"][0]["media_id"], 3)
        with patch.object(photo_search, "PAGE", 2):
            first = self.query()
            self.assertEqual([r["media_id"] for r in first["items"]], [1, 2])
            last = self.query(offset=first["next"])
            self.assertEqual([r["media_id"] for r in last["items"]], [3])
            self.assertEqual(last["previous"], 0)
            self.assertIsNone(last["next"])

    def test_rejects_invalid_filters(self):
        for args in ({"q": ["a" * 161]}, {"scope": ["unknown"]}, {"offset": ["-1"]}, {"other": ["secret"]}):
            with self.assertRaises(ValueError):
                self.search.read(self.c, args)
