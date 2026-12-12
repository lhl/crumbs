"""Private local retrieval over active readings only."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from crumbs import db, descriptions, photo_search, pipeline, text_encoder, text_index as index
from crumbs.sources import removal
from test_checkins import fixture


class Encoder:
    key = "test-encoder"
    dimension = 2

    def __init__(self):
        self.docs = []
        self.queries = []

    def encode(self, terms, *, query=False):
        (self.queries if query else self.docs).extend(terms)
        return np.array([[1, 0] if t in ("soup", "スープ", "miso soup") else
                         [0, 1] if t == "matcha parfait" else [-1, 0] for t in terms], dtype=np.float32)


class TextIndexTests(TestCase):
    def setUp(self):
        self.c = self.enterContext(closing(fixture()))
        self.encoder = Encoder()
        self.enterContext(patch.object(text_encoder, "Encoder", return_value=self.encoder))

    def save(self, mid, dishes):
        with self.c:
            data = json.dumps({"dish_candidates": [{"name": name, "basis": basis} for name, basis in dishes]})
            self.c.execute("UPDATE extractions SET data_json=? WHERE media_id=?", (data, mid))

    def test_replay_and_new_sources_reuse_terms_without_persisting_text(self):
        c = self.c
        before = pipeline.stale_stages(c)
        self.assertEqual(index.build(c), {"distinct_terms": 4, "encoded": 4, "written": 4, "removed": 0,
                                          "recurring_encoded": 0, "recurring_removed": 0})
        self.assertEqual(pipeline.stale_stages(c), before)
        self.assertNotIn("miso soup", str(list(map(tuple, c.execute("SELECT * FROM photo_text_vectors")))))
        self.assertEqual(index.build(c), {"distinct_terms": 4, "encoded": 0, "written": 0, "removed": 0,
                                          "recurring_encoded": 0, "recurring_removed": 0})
        self.save(3, [("  ＭＩＳＯ    SOUP ", "seen")])
        stale = index.related(c, "スープ")
        self.assertEqual((stale["indexed"], stale["expected"]), (3, 4))
        self.assertEqual(stale["items"][0]["field"], "menu")
        self.assertNotIn("soup dumplings", str(stale))
        self.assertEqual(index.build(c), {"distinct_terms": 3, "encoded": 0, "written": 1, "removed": 1,
                                          "recurring_encoded": 1, "recurring_removed": 0})
        self.assertEqual(len(self.encoder.docs), 4)
        first = index.related(c, "スープ")["items"][0]
        self.assertEqual((first["field"], first["photos"], first["media_id"]), ("visible dish", 2, 3))
        self.assertEqual(first["cosine"], 1)
        self.assertNotIn("miso soup", str(index.related(c, "soup")).casefold())
        self.save(3, [("Miso soup", "read_on_receipt")])
        self.assertNotIn("visible dish", str(index.related(c, "スープ")["items"][0]))
        self.assertEqual(index.build(c)["encoded"], 0)
        self.assertEqual(self.encoder.queries, ["スープ", "miso soup", "スープ", "soup", "スープ"])

    def test_selected_captions_and_dishes_only_and_one_result_per_photo(self):
        c = self.c
        with c:
            c.execute("UPDATE extractions SET role='comparator'")
            run = c.execute("INSERT INTO runs(stage,created_by) VALUES('describe','test')").lastrowid
            c.execute("""INSERT INTO photo_descriptions(media_id,model,checkpoint,created_by,data_json,run_id)
                         VALUES(1,?,?,?,?,?)""", (*descriptions.active_key(),
                         json.dumps({"caption": "Warm tea", "dishes_visible": ["Miso soup"],
                                     "privacy_cues": ["omit"], "service_number": "omit"}), run))
        self.assertEqual(index.build(c)["encoded"], 2)
        self.assertEqual(set(self.encoder.docs), {"warm tea", "miso soup"})
        result, = index.related(c, "スープ")["items"]
        self.assertEqual((result["field"], result["source"]), ("visible dish", "description"))
        result, = index.related(c, "miso")["items"]
        self.assertEqual(result["field"], "caption")
        with patch.object(descriptions, "active_key", return_value=("other", "ckpt", "other")):
            self.assertEqual(index.related(c, "tea")["items"], [])
        for query in (" ", "a" * 161):
            with self.assertRaises(ValueError):
                index.related(c, query)

    def test_encoder_changes_and_concurrent_edit_do_not_mix_vector_spaces(self):
        c = self.c
        index.build(c)
        self.encoder.key = "replacement"
        with self.assertRaisesRegex(ValueError, "differ"):
            index.related(c, "soup")
        previous = list(map(tuple, c.execute("SELECT * FROM photo_text_vectors")))
        original = self.encoder.encode

        def concurrent(terms):
            self.assertFalse(c.in_transaction)
            self.save(1, [("other", "seen")])
            return original(terms)

        with patch.object(self.encoder, "encode", side_effect=concurrent), self.assertRaisesRegex(ValueError, "changed"):
            index.build(c)
        self.assertEqual(previous, list(map(tuple, c.execute("SELECT * FROM photo_text_vectors"))))
        stats = index.build(c)
        self.assertEqual((stats["encoded"], stats["removed"]), (3, 4))
        self.assertNotIn("miso soup", str(index.related(c, "スープ")))
        with c:
            c.execute("UPDATE photo_text_vectors SET vector=zeroblob(8)")
        with self.assertRaisesRegex(ValueError, "Invalid text"):
            index.related(c, "soup")
        self.assertEqual(index.build(c)["encoded"], 3)
        self.assertEqual(index.related(c, "soup")["indexed"], 3)

    def test_photo_withdrawal_removes_only_the_affected_vectors(self):
        c = self.c
        with c:
            c.execute("UPDATE visits SET created_by='group-synthetic'")
            c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES('photos','test','test')")
            c.execute("UPDATE media_items SET import_id=2 WHERE id=3")
        pipeline.run(c, inference=False)
        initial = removal.remove(c, 2)
        index.build(c)
        with self.assertRaises(ValueError):
            removal.remove(c, 2, initial["confirmation"])
        plan = removal.remove(c, 2)
        self.assertEqual(plan["effects"]["photo_outputs"]["photo_text_vectors"], 1)
        removal.remove(c, 2, plan["confirmation"])
        self.assertEqual(c.execute("SELECT count(*) FROM photo_text_vectors").fetchone()[0], 3)
        self.assertNotIn("soup dumplings", str(index.related(c, "スープ")))
        self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())
        db.init_schema(c)

    @patch.object(text_encoder, "installed", return_value=True)
    def test_uncertain_reading_follows_current_match_without_reencoding(self, _installed):
        c = self.c
        search = photo_search.PhotoSearch()
        params = {"q": ["スープ"], "scope": ["related"]}
        index.build(c)
        first = search.read(c, params)["items"][0]
        self.assertNotIn("uncertain_reading", first["related"])
        with c:
            c.execute("""UPDATE extractions SET data_json=json_set(data_json,'$.cannot_determine',json('true'))
                         WHERE media_id=1""")
        after = search.read(c, params)["items"][0]
        self.assertEqual(after["related"], first["related"] | {"uncertain_reading": True})
        self.assertEqual(index.related(c, "スープ")["items"][0], after["related"] | {"media_id": 1})
        self.assertEqual(index.build(c)["encoded"], 0)
        with c:
            c.execute("UPDATE extractions SET data_json=json_remove(data_json,'$.cannot_determine')")
        self.assertEqual(search.read(c, params)["items"][0], first)

    @patch.object(text_encoder, "installed", return_value=True)
    def test_caption_match_does_not_inherit_uncertainty_of_a_separate_reading(self, _installed):
        c = self.c
        with c:
            c.execute("""UPDATE extractions SET data_json='{"cannot_determine":true,"visible_text":"omit"}'
                         WHERE media_id=1""")
            run = c.execute("INSERT INTO runs(stage,created_by) VALUES('describe','test')").lastrowid
            c.execute("""INSERT INTO photo_descriptions(media_id,model,checkpoint,created_by,data_json,run_id)
                         VALUES(1,?,?,?,?,?)""", (*descriptions.active_key(), json.dumps({"caption": "miso soup"}), run))
        index.build(c)
        page = photo_search.PhotoSearch().read(c, {"q": ["スープ"], "scope": ["related"]})
        photo = page["items"][0]
        self.assertTrue(photo["uncertain_reading"])
        self.assertEqual(photo["related"]["field"], "caption")
        self.assertNotIn("uncertain_reading", photo["related"])
        self.assertNotIn("omit", json.dumps(page))

    @patch.object(text_encoder, "installed", return_value=True)
    def test_owner_photo_search_loads_lazily_and_refreshes_stale_matches(self, _installed):
        c = self.c
        search = photo_search.PhotoSearch()
        params = {"q": ["スープ"], "scope": ["related"]}
        self.assertFalse(search.read(c, {})["related_available"])
        with self.assertRaises(photo_search.RelatedUnavailable):
            search.read(c, params)
        self.assertIsNone(search.encoder)
        index.build(c)
        self.assertTrue(search.read(c, {})["related_available"])
        self.assertIsNone(search.encoder)
        response = search.read(c, params)
        catalog = search.catalog
        first = response["items"][0]
        self.assertEqual(first["snippets"], [])
        self.assertEqual(first["related"], {"field": "menu", "value": "miso soup", "source": "extraction",
                                            "photos": 1, "cosine": 1.0})
        self.assertEqual(response, search.read(c, params))
        self.assertIs(catalog, search.catalog)
        self.save(1, [("fictional cake", "seen")])
        page = search.read(c, params)
        self.assertNotIn("miso soup", str(page))
        self.assertEqual(page["related"], {"terms": 2, "indexed": 2, "expected": 3})
        self.assertIsNot(catalog, search.catalog)
        with closing(fixture()) as other:
            index.build(other)
            self.assertEqual(response, search.read(other, params))
        with c:
            c.execute("UPDATE photo_text_vectors SET encoder='replaced'")
        with self.assertRaises(photo_search.RelatedUnavailable):
            search.read(c, params)
        self.assertFalse(c.in_transaction)

    def test_fingerprint_is_sensitive_to_nested_weights_config_and_precision(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "dense").mkdir()
        weights = root / "dense" / "model.safetensors"
        weights.write_bytes(b"a")
        first = text_encoder.fingerprint(root, "float32")
        self.assertNotEqual(first, text_encoder.fingerprint(root, "bfloat16"))
        weights.write_bytes(b"b")
        second = text_encoder.fingerprint(root, "float32")
        self.assertNotEqual(first, second)
        (root / "config.json").write_text("{}")
        self.assertNotEqual(second, text_encoder.fingerprint(root, "float32"))

    def test_recurring_readings_skip_runtime_check_identity_and_never_log_queries(self):
        c = self.c
        self.save(3, [("miso soup", "read_on_receipt"), ("rare", "seen"), ("rare", "seen")])
        self.assertEqual(index.build(c)["recurring_encoded"], 1)
        self.assertEqual(index.build(c)["recurring_encoded"], 0)
        self.assertEqual(self.encoder.queries, ["miso soup"])
        with patch.object(text_encoder, "installed", return_value=True), \
                patch.object(text_encoder, "fingerprints", return_value={"float32": self.encoder.key}), \
                patch.object(text_encoder, "Encoder", side_effect=AssertionError("unexpected import")):
            before = c.total_changes
            cached = index.related(c, "  ＭＩＳＯ  soup")
            self.assertEqual(c.total_changes, before)
        with patch.object(text_encoder, "installed", return_value=True), \
                patch.object(text_encoder, "fingerprints", return_value={"float32": "new"}), \
                patch.object(text_encoder, "Encoder", side_effect=ValueError("load new model")):
            with self.assertRaisesRegex(ValueError, "load new model"):
                index.related(c, "miso soup")
        with c:
            c.execute("UPDATE recurring_text_vectors SET vector=zeroblob(8)")
        before = c.total_changes
        self.assertEqual(index.related(c, "miso soup"), cached)
        index.related(c, "never store this")
        self.assertEqual(c.total_changes, before)
        self.assertEqual(self.encoder.queries, ["miso soup", "miso soup", "never store this"])
        self.assertEqual(index.build(c)["recurring_encoded"], 1)
        self.save(3, [("only here", "seen")])
        self.assertEqual(index.build(c)["recurring_removed"], 1)
        self.assertFalse(c.execute("SELECT 1 FROM recurring_text_vectors").fetchone())

    def test_removing_the_anchor_drops_the_repeated_vector_but_keeps_other_photos(self):
        c = self.c
        self.save(2, [("miso soup", "seen")])
        self.save(3, [("miso soup", "seen")])
        with c:
            c.execute("UPDATE visits SET created_by='group-synthetic'")
            c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES('photos','test','test')")
            c.execute("UPDATE media_items SET import_id=2 WHERE id=1")
        pipeline.run(c, inference=False)
        index.build(c)
        plan = removal.remove(c, 2)
        self.assertEqual(plan["effects"]["photo_outputs"]["recurring_text_vectors"], 1)
        removal.remove(c, 2, plan["confirmation"])
        self.assertFalse(c.execute("SELECT 1 FROM recurring_text_vectors").fetchone())
        self.assertEqual(index.related(c, "スープ")["items"][0]["photos"], 2)
        self.assertEqual(index.build(c)["recurring_encoded"], 1)
        self.assertEqual(c.execute("SELECT media_id FROM recurring_text_vectors").fetchone()[0], 2)
        self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())
