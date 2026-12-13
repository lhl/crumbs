"""Role routing, opt-in, credentials, and model-specific evidence selection."""

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from crumbs import agent, classify, config, db, extract, model_endpoints as models, status
from crumbs import decision


class EndpointTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_key_alone_does_not_enable_shisa(self):
        with patch.dict(os.environ, {"SHISA_API_KEY": "synthetic"}):
            for role in ("decision", "vision", "general"):
                target = models.endpoint(role)
                self.assertEqual(target.provider, "glimmer")
                self.assertIsNone(target.key())

    def test_shisa_profile_requires_remote_opt_in_and_key(self):
        os.environ["CRUMBS_MODEL_PROFILE"] = "shisa"
        with self.assertRaisesRegex(ValueError, "CRUMBS_ALLOW_REMOTE_MODELS"):
            models.endpoint("decision")
        os.environ["CRUMBS_ALLOW_REMOTE_MODELS"] = "1"
        for role, model in (("decision", models.SHISA_DECISION), ("vision", models.SHISA_GENERAL),
                            ("general", models.SHISA_GENERAL)):
            target = models.endpoint(role)
            self.assertEqual((target.base_url, target.model), (models.SHISA_URL, model))
            with self.assertRaisesRegex(ValueError, "SHISA_API_KEY"):
                target.key()

    def test_cached_shisa_batches_need_no_credentials_but_missing_work_does(self):
        os.environ.update(CRUMBS_MODEL_PROFILE="shisa", CRUMBS_ALLOW_REMOTE_MODELS="1")
        with sqlite3.connect(":memory:") as conn, patch.object(decision, "client") as client, \
                patch.object(models, "chat") as chat:
            conn.row_factory = sqlite3.Row
            db.init_schema(conn)
            with conn:
                conn.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES('photos','synthetic','synthetic')")
                conn.execute("INSERT INTO media_items(id,content_hash,source_path,rel_path,import_id) "
                             "VALUES(1,'sample','synthetic','synthetic.jpg',1)")
                conn.execute("INSERT INTO labels(media_id,field,value) VALUES(1,'category','food')")
            for labeled in (False, True):
                with self.assertRaisesRegex(ValueError, "SHISA_API_KEY"):
                    classify.classify_all(conn, labeled_only=labeled)
                with conn:
                    conn.execute("INSERT INTO classifications(media_id,model,checkpoint,role,labels_json) "
                                 "VALUES(1,?,?,?,?)", (models.SHISA_DECISION, models.SHISA_DECISION,
                                                      "comparator" if labeled else "production", '{"category":"food"}'))
                self.assertEqual(classify.classify_all(conn, labeled_only=labeled)["classified"], 0)
            with self.assertRaisesRegex(ValueError, "SHISA_API_KEY"):
                extract.extract_all(conn)
            with conn:
                conn.execute("INSERT INTO extractions(media_id,model,checkpoint,data_json) VALUES(1,?,?,'{}')",
                             (models.SHISA_GENERAL, models.SHISA_GENERAL))
            self.assertEqual(extract.extract_all(conn)["extracted"], 0)
            client.assert_not_called()
            chat.assert_not_called()

    def test_override_does_not_forward_default_key(self):
        with patch.dict(os.environ, {"CRUMBS_MODEL_PROFILE": "shisa", "CRUMBS_ALLOW_REMOTE_MODELS": "1",
                                     "SHISA_API_KEY": "synthetic", "CRUMBS_GENERAL_BASE_URL": "https://example.test/service",
                                     "CRUMBS_GENERAL_MODEL": "custom"}):
            target = models.endpoint("general")
            self.assertEqual(target.base_url, "https://example.test/service/v1")
            self.assertIsNone(target.key())
            self.assertEqual(models.endpoint("vision").key(), "synthetic")

    def test_chat_uses_configured_url_model_and_credential(self):
        with patch.dict(os.environ, {"CRUMBS_GENERAL_BASE_URL": "https://example.test/v1/",
                                     "CRUMBS_GENERAL_MODEL": "synthetic-model", "CRUMBS_GENERAL_API_KEY_ENV": "MY_KEY",
                                     "MY_KEY": "synthetic", "CRUMBS_ALLOW_REMOTE_MODELS": "1"}), patch.object(
                                         models.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')
            self.assertEqual(agent._chat([], [], timeout=2)["content"], "ok")
        req = opener.return_value.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://example.test/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer synthetic")
        self.assertEqual(json.loads(req.data)["model"], "synthetic-model")
        self.assertNotIn("chat_template_kwargs", json.loads(req.data))
        self.assertIsInstance(opener.call_args.args[0], models._NoRedirect)

    def test_sdk_adapter_does_not_read_ambient_key_for_custom_endpoint(self):
        sdk = MagicMock()
        sdk.DecisionModel.return_value.__enter__.return_value.classify.return_value = {
            "category": "food", "evidence_types": ["dish"]}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {"shisa_de": sdk}), patch.dict(
            os.environ, {"SHISA_API_KEY": "synthetic", "CRUMBS_DECISION_PROVIDER": "shisa-de",
                         "CRUMBS_DECISION_MODEL": "custom-de", "CRUMBS_DECISION_BASE_URL": "http://localhost:9000"}
        ):
            path = Path(tmp) / "synthetic.jpg"
            path.write_bytes(b"synthetic")
            self.assertEqual(classify.classify_one(path)["parsed"],
                             {"category": "food", "evidence_types": ["dish"], "confidence": "low"})
        self.assertEqual(sdk.DecisionModel.call_args.kwargs["api_key"], "")
        client = sdk.DecisionModel.return_value.__enter__.return_value
        self.assertEqual(client.classify.call_args.args[1], decision.HEADS)
        self.assertTrue(client.classify.call_args.kwargs["image"].startswith("data:image/jpeg;base64,"))

    def test_decision_keeps_complete_scores_without_another_call_or_raw_metadata(self):
        class Result(dict):
            answers: dict
            raw: dict

        dist = dict.fromkeys(decision.CATEGORIES, .05)
        dist["food"] = .8
        result = Result(category="food", evidence_types=["dish"])
        result.answers = {"category": SimpleNamespace(score_semantics="option-softmax", probabilities=dist)}
        result.raw = {f"evidence_types:{kind}": {"noul": .9 if kind == "dish" else .01, "requests": ["omit-this"]}
                      for kind in decision.EVIDENCE_ENUM}
        sdk = MagicMock()
        sdk.classify.return_value = result
        with patch.object(decision, "model_image", return_value="synthetic"):
            output = decision.classify_photo(sdk, None, None)
        self.assertEqual(sdk.classify.call_count, 1)
        self.assertFalse(sdk.classify.call_args.kwargs["calibrated"])
        self.assertEqual(output["parsed"]["confidence"], "low")
        self.assertEqual(output["created_by"], "classify-shisa-de-v1")
        self.assertEqual(output["parsed"]["category_probs"], dist)
        self.assertEqual(output["parsed"]["evidence_probs"]["menu"], .01)
        self.assertNotIn("omit-this", json.dumps(output))
        result.answers["category"].score_semantics = "conditional-on-finalists"
        result.raw["evidence_types:dish"]["noul"] = float("nan")
        self.assertEqual(decision._scores(result), {})

    def test_split_roles_select_distinct_stored_results_and_route_ask_pixels(self):
        env = {"CRUMBS_DECISION_MODEL": "test-decision", "CRUMBS_DECISION_BASE_URL": "http://localhost:9001",
               "CRUMBS_VISION_MODEL": "test-vision", "CRUMBS_VISION_BASE_URL": "http://localhost:9002"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env), patch.object(
            config, "ANALYSIS_DIR", Path(tmp)
        ), sqlite3.connect(":memory:") as conn:
            conn.row_factory = sqlite3.Row
            db.init_schema(conn)
            conn.execute("INSERT INTO source_imports (kind, scope, source_ref) VALUES ('photos', 'synthetic', 'synthetic')")
            conn.execute("INSERT INTO media_items (id, content_hash, source_path, rel_path, import_id) "
                         "VALUES (1, 'testhash', 'synthetic', 'synthetic.jpg', 1)")
            (Path(tmp) / "testhash.jpg").write_bytes(b"synthetic")
            for model, category in (("test-decision", "food"), (config.LOCAL_MODEL, "personal")):
                conn.execute("INSERT INTO classifications (media_id, model, checkpoint, labels_json) VALUES (1,?,?,?)",
                             (model, model, json.dumps({"category": category})))
            self.assertEqual(conn.execute("SELECT model FROM current_classification").fetchone()[0], "test-decision")
            self.assertEqual(len(extract.extraction_targets(conn)), 1)
            parsed = {"visible_text": "Synthetic Cafe", "dish_candidates": [],
                      "place_name_candidates": [], "cannot_determine": False}
            with patch.object(models, "chat", return_value={"choices": [{"message": {
                "content": json.dumps(parsed)}}]}) as chat:
                with self.assertRaisesRegex(ValueError, "transaction"):
                    extract.extract_all(conn, workers=1)
                chat.assert_not_called()
                conn.commit()
                self.assertEqual(extract.extract_all(conn, workers=1)["extracted"], 1)
                self.assertIn("Synthetic Cafe", agent._vision(conn, 1, "Read the sign") or "")
                self.assertEqual([c.args[0].model for c in chat.call_args_list], ["test-vision", "test-vision"])
                self.assertNotIn("chat_template_kwargs", chat.call_args.args[1])
            self.assertEqual(conn.execute("SELECT model FROM current_extraction").fetchone()[0], "test-vision")
            self.assertEqual(extract.extraction_targets(conn), [])

    def test_health_follows_general_model(self):
        with patch.dict(os.environ, {"CRUMBS_GENERAL_BASE_URL": "http://localhost:9003",
                                     "CRUMBS_GENERAL_MODEL": "general"}), patch.object(
                                         models, "models", return_value={"data": [{"id": "general"}]}) as listed:
            self.assertEqual(status.probe_general()["state"], "ready")
            self.assertEqual(listed.call_args.args[0].base_url, "http://localhost:9003/v1")
            listed.return_value = {"data": [{"id": "another"}]}
            self.assertEqual(status.probe_general()["state"], "error")

    def test_profile_switch_cannot_change_other_connections(self):
        from test_ask_review import build_store

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "test.db"
            local = db.connect(path)
            db.init_schema(local)
            build_store(local)
            local.execute("INSERT INTO classifications (media_id, model, checkpoint, labels_json) "
                          "VALUES (1, ?, 'synthetic', '{}')", (models.SHISA_DECISION,))
            local.commit()
            workers = db.ThreadLocalConnection(path)
            self.assertEqual(workers.execute("SELECT count(*) FROM current_extraction").fetchone()[0], 3)
            with patch.dict(os.environ, CRUMBS_MODEL_PROFILE="shisa", CRUMBS_ALLOW_REMOTE_MODELS="1"):
                hosted = db.connect(path)
                db.init_schema(hosted)
                self.assertEqual(hosted.execute("SELECT model FROM current_classification").fetchone()[0],
                                 models.SHISA_DECISION)
                self.assertEqual(hosted.execute("SELECT count(*) FROM current_extraction").fetchone()[0], 0)
                with patch.object(models.Endpoint, "key", return_value=None):
                    self.assertEqual(extract.extract_all(hosted)["targets"], 0)
                self.assertEqual(local.execute("SELECT count(*) FROM current_classification").fetchone()[0], 3)
                self.assertEqual(workers.execute("SELECT count(*) FROM current_extraction").fetchone()[0], 3)
                self.assertEqual(workers.execute("SELECT count(*) FROM visit_place_candidates").fetchone()[0], 1)
                self.assertEqual(local.execute("SELECT count(*) FROM sqlite_master WHERE name IN "
                                               "('current_extraction','current_classification')").fetchone()[0], 0)
                hosted.close()
            workers.close()
            local.close()
