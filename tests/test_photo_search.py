"""Owner-only search, synthetic documents and camera records."""
import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import agent, ask, descriptions, history, photo_search, pipeline
from test_agent import FakeGlimmer, call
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

    def test_time_scope_tracks_estimates_without_a_change_to_the_photo(self):
        from crumbs import tz

        c = self.c
        self.assertEqual(self.query(scope="estimated")["total"], 0)
        c.execute("UPDATE media_items SET captured_offset_min=NULL WHERE id=2")
        local, = self.query(scope="no-offset")["items"]
        self.assertEqual((local["media_id"], local["offset_min"], local["tz_source"]), (2, None, None))
        c.execute("""INSERT INTO tz_estimates(media_id,offset_min,method,created_by)
                     VALUES(2,345,'checkin-bracket',?)""", (tz.ALGO,))
        found, = self.query(scope="estimated")["items"]
        self.assertEqual((found["media_id"], found["tz_source"], found["offset_min"]), (2, "checkin-bracket", 345))
        self.assertEqual(self.query(scope="no-offset")["total"], 0)
        c.execute("DELETE FROM tz_estimates")
        self.assertEqual(self.query(scope="estimated")["total"], 0)
        self.assertEqual(self.query(scope="no-offset")["total"], 1)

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

    def test_uncertainty_and_recovered_classification_are_independent_photo_filters(self):
        c = self.c
        self.assertEqual(self.query(scope="uncertain")["total"], 0)
        with c:
            c.execute("""UPDATE extractions SET data_json=json_set(data_json,'$.cannot_determine',json('true'))
                         WHERE media_id=1""")
            c.execute("""UPDATE extractions SET data_json='{"cannot_determine":true,"visible_text":" "}'
                         WHERE media_id=2""")
            c.execute("""UPDATE classifications SET raw_json='{"recovered":true,"private":"omit"}'
                         WHERE media_id=3""")
        item, = self.query(scope="uncertain")["items"]
        self.assertEqual(item["media_id"], 1)
        self.assertTrue(item["uncertain_reading"])
        self.assertNotIn("classification_recovered", item)
        self.assertEqual(self.query("fish", "uncertain")["items"], self.query("fish")["items"])
        self.assertFalse(self.query("fish", "recovered")["items"])
        other, = self.query(scope="recovered")["items"]
        self.assertEqual(other["media_id"], 3)
        self.assertTrue(other["classification_recovered"])
        self.assertNotIn("uncertain_reading", other)
        self.assertNotIn("omit", json.dumps(other))
        with c:
            c.execute("UPDATE classifications SET raw_json='{}'")
            c.execute("UPDATE extractions SET role='comparator'")
        self.assertEqual(self.query(scope="uncertain")["total"], 0)
        self.assertEqual(self.query(scope="recovered")["total"], 0)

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

    def test_owner_tool_matches_active_visual_fields_and_cites_only_visible_clues(self):
        self.save(1, TRAIN)
        search = call("search_photos", text="ＴＲＡＩＮ arrives", city="Kyoto", month="2025-11")
        fake = FakeGlimmer({"tool_calls": [search]}, {"content": "The caption suggests a train [p1]."})
        result = agent.run_agent(self.c, "Photo of a train?", chat=fake)
        self.assertEqual(result["status"], "answered")
        self.assertIn("search_photos", fake.sent[0]["tools"])
        card, = result["results"]
        self.assertEqual(card["visual_clues"], {"caption": TRAIN["caption"]})
        self.assertIn("Model clues · caption · A train arrives.", ask._card_line(card))
        sent = fake.sent[-1]["messages"][-1]["content"]
        for private in ("EX 42", "faces", "omit", "gps", "visible_text", "people"):
            self.assertNotIn(private, sent)
        tools = agent.Tools(self.c)
        for params in ({"month": "2024"}, {"city": "Taipei"}, {"month": "2025-11-25"}):
            self.assertFalse(tools.search_photos("train", **params)["photos"])
        for text in ("EX 42", "faces", "unmatched train"):
            self.assertFalse(tools.search_photos(text)["photos"])
        self.assertIn("error", tools.call("search_photos", {"text": "train", "month": "2025-02-29"}))
        with patch.object(descriptions, "active_key", return_value=("other", "other", "other")):
            self.assertFalse(tools.search_photos("train")["photos"])
            self.assertEqual(tools.search_photos("food")["photos"][0]["visual_clues"], {"category": "food"})
        self.c.execute("DELETE FROM visit_media WHERE media_id=1")
        self.assertFalse(tools.search_photos("train")["photos"])
        self.assertEqual(self.query("train", "ungrouped")["total"], 1)

    def test_read_only_agent_cannot_request_caption_tool_even_by_name(self):
        self.save(1, TRAIN)
        fake = FakeGlimmer({"tool_calls": [call("search_photos", text="train")]}, {"content": "Train [p1]"})
        result = agent.run_agent(self.c, "Train?", chat=fake, owner=False)
        self.assertEqual(result["status"], "unknown")
        self.assertNotIn("search_photos", fake.sent[0]["tools"])
        self.assertIn("unknown tool", fake.sent[1]["messages"][-1]["content"])
        self.assertNotIn(TRAIN["caption"], json.dumps(fake.sent))

    def test_only_shown_visual_hits_can_be_reread(self):
        self.save(1, TRAIN)
        self.save(2, TRAIN)
        tools = agent.Tools(self.c)
        with patch.object(agent, "MAX_CARDS", 1):
            result = tools.search_photos("train")
        self.assertTrue(result["more"])
        self.assertEqual(result["returned"], 1)
        self.assertEqual(set(tools.photos), {2})  # newer photo
        self.assertIn("error", tools.call("look_at_photos", {"photo_ids": [1], "question": "details?"}))

    def test_day_only_and_unknown_are_searchable_without_an_invented_clock(self):
        self.c.execute("UPDATE media_items SET captured_local=NULL WHERE id=3")
        self.c.execute("UPDATE media_items SET captured_local='2015-01-01 00:00:00',captured_precision='day' WHERE id=2")
        self.assertEqual(self.query("2015")["items"][0]["captured_local"], "2015-01-01")
        self.assertEqual(self.query("00:00")["total"], 0)
        self.assertEqual(self.query(scope="undated")["items"][0]["media_id"], 3)
        day, = self.query(scope="date-only")["items"]
        self.assertEqual((day["media_id"], day["offset_min"], day["tz_source"]), (2, None, None))
        self.assertEqual(self.query(scope="no-offset")["total"], 0)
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
