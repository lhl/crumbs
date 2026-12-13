"""Synthetic model-server contract and resumability checks; no model/GPU needed."""

import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from crumbs import classify, config, db, extract, model_batch, model_endpoints, pipeline


EVIDENCE = {"visible_text": "Synthetic Cafe", "dish_candidates": [],
            "place_name_candidates": [], "cannot_determine": False}
TRIAGE = {"category": "food", "evidence_types": ["dish"], "confidence": "high"}


class ModelHandler(BaseHTTPRequestHandler):
    bodies = []
    unavailable = False

    def log_message(self, format, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.bodies.append(body)
        if self.unavailable:
            self.send_error(503, "Synthetic model unavailable")
            return
        schema = body["response_format"]
        schema = schema.get("schema") or schema["json_schema"]["schema"]
        parsed = TRIAGE if "category" in schema["properties"] else EVIDENCE
        raw = json.dumps({"choices": [{"message": {"content": json.dumps(parsed)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "crumbs.db"
        self.analysis = self.root / "analysis"
        self.analysis.mkdir()
        self.conn = db.connect(self.path)
        db.init_schema(self.conn)
        self.conn.execute("INSERT INTO source_imports (kind, scope, source_ref) "
                          "VALUES ('photos', 'synthetic', 'synthetic')")
        for i in range(1, 6):
            self.conn.execute("INSERT INTO media_items (id, content_hash, source_path, rel_path, import_id) "
                              "VALUES (?, ?, 'synthetic', 'synthetic.jpg', 1)", (i, f"hash{i}"))
            (self.analysis / f"hash{i}.jpg").write_bytes(b"synthetic image for fake server")
            self.conn.execute("INSERT INTO classifications (media_id, model, checkpoint, labels_json) "
                              "VALUES (?, ?, 'synthetic-triage', ?)",
                              (i, classify.MODEL, json.dumps(TRIAGE)))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def test_status_reports_incremental_and_standalone_photo_counts(self):
        c = self.conn
        checkpoint = "synthetic-current"
        c.execute("UPDATE classifications SET checkpoint=? WHERE media_id=1", (checkpoint,))
        c.execute("UPDATE classifications SET labels_json='{}' WHERE media_id=4")
        c.execute("UPDATE classifications SET role='comparator',checkpoint=? WHERE media_id=5", (checkpoint,))
        for mid, source, role in ((1, "older", "production"), (2, checkpoint, "production"),
                                  (3, checkpoint, "comparator")):
            c.execute("INSERT INTO extractions(media_id,model,checkpoint,role,data_json) VALUES(?,?,?,?,?)",
                      (mid, classify.MODEL, source, role, json.dumps(EVIDENCE)))
        c.commit()
        with patch.object(config, "GLIMMER_MODEL", checkpoint), \
                patch.object(model_endpoints, "chat", side_effect=AssertionError("unexpected model request")):
            before = c.total_changes
            report = pipeline.status(c)
            self.assertEqual(c.total_changes, before)
            self.assertEqual(report["pending"], {"classify": 1, "extract": 1, "embed": 5})
            self.assertEqual(report["standalone_pending"], {"classify": 4, "extract": 2})
            with patch.object(extract, "extract_one", return_value={"parsed": EVIDENCE, "content": ""}) as reader:
                extract.extract_all(c)
                self.assertEqual(reader.call_count, report["standalone_pending"]["extract"])
            with patch.object(classify, "classify_one", return_value={"parsed": TRIAGE, "raw": {}}) as classifier:
                classify.classify_all(c)
                self.assertEqual(classifier.call_count, report["standalone_pending"]["classify"])
            # Newly routed photos now need reading in both modes.
            updated = pipeline.status(c)
            self.assertEqual(updated["standalone_pending"], {"classify": 0, "extract": 2})
            self.assertEqual(updated["pending"]["extract"], 2)

    def test_truncated_extraction_retries_without_accepting_prefix(self):
        requests = []

        def response(request, timeout):
            requests.append(json.loads(request.data))
            content = json.dumps(EVIDENCE)
            # Even syntactically complete JSON must not mask a token-cap stop.
            reason = "length" if len(requests) == 1 else "stop"
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": content},
                                                      "finish_reason": reason}]}).encode())

        with patch.object(model_endpoints.urllib.request.OpenerDirector, "open", side_effect=response):
            result = extract.extract_one(self.analysis / "hash1.jpg")
        self.assertEqual(result["parsed"], EVIDENCE)
        self.assertEqual(result["created_by"], "extract-v2-dry-long")
        self.assertEqual([r["max_tokens"] for r in requests], [1100, 4096])
        self.assertNotIn("dry_multiplier", requests[0])
        self.assertEqual(requests[0]["messages"][0]["content"][1]["text"], extract.PROMPT)
        self.assertTrue(requests[1]["messages"][0]["content"][1]["text"].endswith(extract.LONG_READ))
        self.assertEqual(requests[1]["temperature"], 0.8)
        self.assertEqual(requests[1]["dry_multiplier"], 0.8)
        self.assertEqual(requests[1]["dry_allowed_length"], 6)
        self.assertEqual(requests[1]["dry_penalty_last_n"], 128)

    def test_hosted_and_other_dialects_keep_standard_retry(self):
        for provider, model, local in (("openai", "sample", False), ("openai", "sample", True),
                                       ("glimmer", "", False), ("glimmer", "synthetic-fp8", True)):
            target = model_endpoints.Endpoint("http://localhost/v1", model, provider, local=local)
            with self.subTest(target=target), patch.object(config, "GLIMMER_MODEL", model):
                body, method = extract._request(target, "synthetic", retry=True)
                self.assertEqual(method, "extract-v1-long")
                self.assertEqual(body["max_tokens"], 4096)
                self.assertEqual(body["temperature"], 0.2)
                self.assertFalse(any(key.startswith("dry_") for key in body))
                self.assertEqual(body["messages"][0]["content"][1]["text"], extract.PROMPT)
                for retry in (False, True):
                    body, method = classify._request(target, "synthetic", retry=retry)
                    self.assertEqual(method, "classify-v1-long" if retry else "classify-v1")
                    self.assertEqual(body["max_tokens"], 32768 if retry else 8192)
                    self.assertFalse(any(key.startswith("dry_") for key in body))
                    self.assertEqual(body["messages"][0]["content"][1]["text"], classify.PROMPT)

    def test_read_selected_skips_existing_active_results_and_never_expands_to_all(self):
        c = self.conn
        c.execute("DELETE FROM classifications WHERE media_id=1")
        c.execute("UPDATE classifications SET labels_json='{}' WHERE media_id=2")
        for mid, role in ((2, "comparator"), (3, "production")):
            c.execute("INSERT INTO extractions(media_id,model,checkpoint,role,data_json) VALUES(?,?,'old',?,?)",
                      (mid, classify.MODEL, role, json.dumps(EVIDENCE)))
        c.commit()
        result = {"parsed": EVIDENCE, "content": "synthetic", "created_by": "extract-v1"}
        with patch.object(extract, "extract_one", return_value=result) as reader:
            for bad in ([], ["0"], ["all"], ["1", "all"], ["2", "999"], ["2", "01"]):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    extract.read_selected(c, bad)
            with patch.dict(os.environ, CRUMBS_PRODUCTION_MODEL="another"), \
                    patch.object(config, "PRODUCTION_MODEL", "another"), self.assertRaisesRegex(ValueError, "writer"):
                extract.read_selected(c, ["1"])
            reader.assert_not_called()
            self.assertFalse(c.execute("SELECT 1 FROM runs").fetchone())
            selected = ["2", "3", "1", "1"]
            self.assertEqual(extract.read_selected(c, selected),
                             {"selected": 3, "cached": 1, "extracted": 2, "targets": 2, "unattempted": 0, "failed": 0})
            self.assertEqual(extract.read_selected(c, selected)["cached"], 3)
            self.assertEqual([call.args[0].name for call in reader.call_args_list], ["hash1.jpg", "hash2.jpg"])
        self.assertEqual(c.execute("SELECT count(*) FROM extractions").fetchone()[0], 4)
        self.assertEqual(c.execute("SELECT count(*) FROM current_extraction e JOIN runs r ON r.id=e.run_id "
                                   "WHERE r.stage='read-photos' AND r.status='ok' AND e.created_by='extract-v1'").fetchone()[0], 2)

    def test_read_selected_resumes_after_partial_failure_and_preserves_newer_reading(self):
        c = self.conn
        ok = {"parsed": EVIDENCE, "content": "synthetic"}
        with patch.object(extract, "extract_one", side_effect=[ok, ValueError("omit")]):
            result = extract.read_selected(c, ["1", "2"])
            self.assertEqual((result["extracted"], result["failed"]), (1, 1))
            self.assertNotIn("omit", json.dumps(result))
            issue, = pipeline.status(c)["unfinished_runs"]
            self.assertEqual((issue["stage"], issue["progress"]["saved"]), ("read-photos", 1))
        with patch.object(extract, "extract_one", return_value=ok) as reader:
            result = extract.read_selected(c, ["1", "2"])
            self.assertEqual((result["extracted"], result["cached"]), (1, 1))
            self.assertEqual(reader.call_args.args[0].name, "hash2.jpg")
            self.assertFalse(pipeline.status(c)["unfinished_runs"])

        def newer(*args, **kwargs):
            with contextlib.closing(db.connect(self.path)) as other, other:
                other.execute("INSERT INTO extractions(media_id,model,checkpoint,data_json) VALUES(3,?,'new',?)",
                              (classify.MODEL, json.dumps(EVIDENCE)))
            return ok

        with patch.object(extract, "extract_one", side_effect=newer), self.assertRaisesRegex(ValueError, "changed"):
            extract.read_selected(c, ["3"])
        self.assertEqual(c.execute("SELECT checkpoint FROM current_extraction WHERE media_id=3").fetchone()[0], "new")
        self.assertEqual(c.execute("SELECT count(*) FROM extractions").fetchone()[0], 3)

    def test_classify_selected_validates_before_sending_and_skips_complete_results(self):
        c = self.conn
        with c:
            c.execute("UPDATE classifications SET role='comparator' WHERE media_id=1")
            c.execute("""UPDATE classifications SET raw_json='{"recovered":true}' WHERE media_id IN (2,4)""")
            c.execute("""UPDATE classifications SET raw_json='{"recovered":1}' WHERE media_id=3""")
        result = {"parsed": TRIAGE, "raw": {}, "created_by": "test-classifier"}
        with patch.object(classify, "classify_one", return_value=result) as reader:
            for invalid in ([], ["all"], ["0"], ["1", "unknown"], ["1", "6"]):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    classify.classify_selected(c, invalid)
            with patch.dict(os.environ, {"CRUMBS_PRODUCTION_MODEL": "different"}), \
                    patch.object(config, "PRODUCTION_MODEL", "different"), self.assertRaisesRegex(ValueError, "writer"):
                classify.classify_selected(c, ["1"])
            reader.assert_not_called()
            self.assertFalse(c.execute("SELECT 1 FROM runs").fetchone())
            ids = ["3", "1", "2", "1"]
            stats = classify.classify_selected(c, ids)
            self.assertEqual(stats, {"selected": 3, "cached": 1, "recovered_before": 1, "pending_before": 2,
                                     "classified": 2, "failed": 0, "unattempted": 0})
            with patch.object(model_endpoints, "batch_targets", side_effect=AssertionError):
                self.assertEqual(classify.classify_selected(c, ids)["cached"], 3)
            self.assertEqual([call.args[0].name for call in reader.call_args_list], ["hash1.jpg", "hash2.jpg"])
        self.assertEqual(c.execute("SELECT count(*) FROM classifications").fetchone()[0], 7)
        self.assertEqual(c.execute("SELECT count(*) FROM current_classification c JOIN runs r ON r.id=c.run_id "
                                   "WHERE r.stage='classify-photos' AND r.status='ok' "
                                   "AND c.created_by='test-classifier'").fetchone()[0], 2)
        self.assertEqual(c.execute("SELECT media_id FROM current_classification WHERE recovered_prefix").fetchone()[0], 4)
        self.assertEqual(pipeline.status(c)["counts"]["recovered_classifications"], 1)
        self.assertFalse(c.execute("SELECT 1 FROM extractions").fetchone())

    def test_classify_selected_resumes_and_never_supersedes_a_concurrent_edit(self):
        c = self.conn
        with c:
            c.execute("""UPDATE classifications SET raw_json='{"recovered":true}'""")
        ok = {"parsed": TRIAGE, "raw": {}}
        with patch.object(classify, "classify_one", side_effect=[ok, ValueError("omit")]):
            stats = classify.classify_selected(c, ["1", "2"])
            self.assertEqual((stats["classified"], stats["failed"]), (1, 1))
            self.assertNotIn("omit", json.dumps(stats))
            issue, = pipeline.status(c)["unfinished_runs"]
            self.assertEqual((issue["stage"], issue["progress"]["saved"]), ("classify-photos", 1))
        with patch.object(classify, "classify_one", return_value=ok) as reader:
            stats = classify.classify_selected(c, ["1", "2"])
            self.assertEqual((stats["classified"], stats["cached"]), (1, 1))
            self.assertEqual(reader.call_args.args[0].name, "hash2.jpg")
            self.assertFalse(pipeline.status(c)["unfinished_runs"])

        def concurrent(*args, **kwargs):
            with contextlib.closing(db.connect(self.path)) as other, other:
                other.execute("UPDATE classifications SET raw_json='{}' WHERE media_id=3")
            return ok

        with patch.object(classify, "classify_one", side_effect=concurrent), self.assertRaisesRegex(ValueError, "changed"):
            classify.classify_selected(c, ["3"])
        self.assertEqual(c.execute("SELECT count(*) FROM classifications WHERE media_id=3").fetchone()[0], 1)
        self.assertFalse(c.execute("SELECT recovered_prefix FROM current_classification WHERE media_id=3").fetchone()[0])

    def test_indeterminate_without_clues_is_an_abstention(self):
        blank = {**EVIDENCE, "visible_text": " \n ", "cannot_determine": True}
        self.assertFalse(extract.uncertain_reading(blank))
        self.assertFalse(extract.uncertain_reading(EVIDENCE))
        self.assertFalse(extract.uncertain_reading({"visible_text": "Synthetic"}))
        self.assertTrue(extract.uncertain_reading({**blank, "dish_candidates": [{"name": "Soup", "basis": "seen"}]}))
        self.assertTrue(extract.uncertain_reading({**blank, "place_name_candidates": [{"name": "Demo", "basis": "menu"}]}))

    def test_verify_repairs_only_invalid_active_extractions_and_keeps_originals(self):
        c = self.conn
        old = {**EVIDENCE, "place_name_candidates": [{"name": "Example", "basis": "unrecognized"}]}
        # The first photo no longer routes to extraction. A newer valid read,
        # a comparison and another model's read must all stay out of the batch.
        c.execute("UPDATE classifications SET labels_json='{}' WHERE media_id=1")
        for mid, model, role, data in (
            (1, classify.MODEL, "production", old), (2, classify.MODEL, "production", {}),
            (2, classify.MODEL, "production", {**EVIDENCE, "cannot_determine": True}),
            (3, classify.MODEL, "comparator", old),
            (4, "different", "production", old),
        ):
            c.execute("INSERT INTO extractions(media_id,model,checkpoint,role,data_json) VALUES(?,?,'old',?,?)",
                      (mid, model, role, json.dumps(data)))
        c.commit()
        before = c.execute("SELECT * FROM extractions ORDER BY id").fetchall()
        with patch.object(extract, "extract_one", return_value={"parsed": EVIDENCE, "content": "test"}) as reader:
            self.assertEqual(extract.verify(c), {"checked": 2, "uncertain_before": 1, "invalid_before": 1, "remaining": 1})
            reader.assert_not_called()
            with patch.dict(os.environ, {"CRUMBS_VISION_BASE_URL": "http://127.0.0.1", "CRUMBS_VISION_MODEL": "different"}), \
                    self.assertRaisesRegex(ValueError, "differ from the writer"):
                extract.verify(c, reread=True)
            reader.assert_not_called()
            result = extract.verify(c, reread=True)
            self.assertEqual(result["remaining"], 0)
            self.assertEqual(result["reread"]["extracted"], 1)
            self.assertEqual(extract.verify(c, reread=True),
                             {"checked": 2, "uncertain_before": 1, "invalid_before": 0, "remaining": 0})
            self.assertEqual(reader.call_count, 1)
            self.assertEqual(reader.call_args.args[0].name, "hash1.jpg")
        after = c.execute("SELECT * FROM extractions ORDER BY id").fetchall()
        self.assertEqual(after[:-1], before)
        self.assertEqual(json.loads(after[-1]["data_json"]), EVIDENCE)

    def test_invalid_read_recheck_outage_and_newer_result(self):
        c = self.conn
        c.execute("INSERT INTO extractions(media_id,model,checkpoint,data_json) VALUES(1,?,'old','invalid JSON')",
                  (classify.MODEL,))
        c.commit()
        with patch.object(extract, "extract_one", side_effect=TimeoutError("omit")):
            result = extract.verify(c, reread=True)
            self.assertEqual(result["remaining"], 1)
            self.assertEqual(result["reread"]["failed"], 1)
            self.assertNotIn("omit", json.dumps(result))
        self.assertEqual(c.execute("SELECT count(*) FROM extractions").fetchone()[0], 1)

        def newer(*args, **kwargs):
            with contextlib.closing(db.connect(self.path)) as other, other:
                other.execute("INSERT INTO extractions(media_id,model,checkpoint,data_json) VALUES(1,?,'new',?)",
                              (classify.MODEL, json.dumps(EVIDENCE)))
            return {"parsed": EVIDENCE, "content": "late"}

        with patch.object(extract, "extract_one", side_effect=newer), self.assertRaisesRegex(ValueError, "changed"):
            extract.verify(c, reread=True)
        self.assertEqual(c.execute("SELECT checkpoint FROM current_extraction").fetchone()[0], "new")
        self.assertEqual(c.execute("SELECT count(*) FROM extractions").fetchone()[0], 2)

    def test_repeated_invalid_output_remains_a_failure(self):
        raw = json.dumps({"choices": [{"message": {"content": '{"visible_text": "unfinished'},
                                      "finish_reason": "length"}]}).encode()
        with patch.object(model_endpoints.urllib.request.OpenerDirector, "open", side_effect=lambda *a, raw=raw, **k: io.BytesIO(raw)) as send:
            with self.assertRaisesRegex(ValueError, "token budget"):
                extract.extract_one(self.analysis / "hash1.jpg")
        self.assertEqual(send.call_count, 2)

    def test_filtered_or_refused_json_does_not_become_evidence_or_retry(self):
        for reader, record in ((classify.classify_one, TRIAGE), (extract.extract_one, EVIDENCE)):
            for reason, refusal in (("content_filter", None), ("error", None),
                                    ("stop", "declined"), ("length", "declined")):
                choice = {"finish_reason": reason, "message": {"content": json.dumps(record), "refusal": refusal}}
                with self.subTest(reader=reader, reason=reason), \
                        patch.object(model_endpoints, "chat", return_value={"choices": [choice]}) as send:
                    with self.assertRaises(ValueError):
                        reader(self.analysis / "hash1.jpg")
                    self.assertEqual(send.call_count, 1)

    def test_extraction_field_validation(self):
        invalid = [{}, {**EVIDENCE, "cannot_determine": "false"},
                   {**EVIDENCE, "visible_text": []}, {**EVIDENCE, "dish_candidates": "dish"},
                   {**EVIDENCE, "dish_candidates": [{"name": "dish", "basis": "guessed"}]},
                   {**EVIDENCE, "place_name_candidates": [{"name": 123, "basis": "signage"}]}]
        for parsed in invalid:
            with self.subTest(parsed=parsed), self.assertRaises(ValueError):
                extract.validate_extraction(parsed)
        self.assertEqual(extract.validate_extraction(EVIDENCE), EVIDENCE)

    def test_request_dialects(self):
        for model in ("", "synthetic-fp8"):
            with self.subTest(model=model), patch.object(config, "GLIMMER_MODEL", model):
                body = config.glimmer_body([], 100, extract.SCHEMA)
                if model:
                    self.assertEqual(body["model"], model)
                    self.assertEqual(body["response_format"]["json_schema"]["schema"], extract.SCHEMA)
                    self.assertEqual(body["chat_template_kwargs"], {"reasoning_strength": "none"})
                    self.assertEqual(body["messages"], [{"role": "assistant", "content": ""}])
                    self.assertFalse(body["add_generation_prompt"])
                    self.assertTrue(body["continue_final_message"])
                else:
                    self.assertNotIn("model", body)
                    self.assertEqual(body["response_format"]["schema"], extract.SCHEMA)
                    self.assertEqual(body["chat_template_kwargs"], {"reasoning_effort": "none"})
                    self.assertNotIn("continue_final_message", body)

    def test_classification_retries_length_with_larger_budget(self):
        bodies = []

        def response(request, timeout):
            bodies.append(json.loads(request.data))
            reason = "length" if len(bodies) == 1 else "stop"
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(TRIAGE)},
                                                       "finish_reason": reason}]}).encode())

        with patch.object(model_endpoints.urllib.request.OpenerDirector, "open", side_effect=response):
            result = classify.classify_one(self.analysis / "hash1.jpg")
        self.assertEqual(result["parsed"]["category"], "food")
        self.assertEqual(result["created_by"], "classify-v3-dry-long")
        self.assertEqual([b["max_tokens"] for b in bodies], [1024, 2048])
        self.assertEqual(bodies[0]["messages"][0]["content"][1]["text"], classify.LOCAL_PROMPT)
        self.assertEqual(bodies[1]["messages"][0]["content"][1]["text"], classify.LOCAL_PROMPT + " " + classify.SHORT_READ)
        self.assertNotEqual(classify.LOCAL_PROMPT, classify.PROMPT)
        for cue in classify.EVIDENCE_ENUM:
            self.assertIn(cue, classify.LOCAL_PROMPT)
        self.assertNotIn("dry_multiplier", bodies[0])
        self.assertTrue(bodies[1]["messages"][0]["content"][1]["text"].endswith(classify.SHORT_READ))
        self.assertEqual(bodies[1]["dry_multiplier"], 0.8)
        self.assertEqual(bodies[0]["messages"][0]["content"][0], bodies[1]["messages"][0]["content"][0])

    def test_gguf_tag_distinguishes_first_pass_from_exhausted_retries(self):
        for reason, limit in (("stop", 1), ("length", 2)):
            choice = {"message": {"content": json.dumps(TRIAGE)}, "finish_reason": reason}
            with self.subTest(reason=reason), patch.object(model_endpoints, "chat", return_value={"choices": [choice]}) as send:
                if limit == 1:
                    result = classify.classify_one(self.analysis / "hash1.jpg")
                    self.assertEqual(result["created_by"], "classify-v3-local")
                else:
                    with self.assertRaisesRegex(ValueError, "token budget"):
                        classify.classify_one(self.analysis / "hash1.jpg")
                self.assertEqual(send.call_count, limit)

    def test_classification_rejects_truncated_and_malformed_outputs(self):
        cases = [(TRIAGE, "length"),
                 ({"category": "food", "evidence_types": []}, "stop"),
                 ({**TRIAGE, "evidence_types": "dish"}, "stop"),
                 ({**TRIAGE, "confidence": "certain"}, "stop")]
        for parsed, reason in cases:
            raw = json.dumps({"choices": [{"message": {"content": json.dumps(parsed)},
                                           "finish_reason": reason}]}).encode()
            with self.subTest(parsed=parsed, reason=reason), patch.object(
                    model_endpoints.urllib.request.OpenerDirector, "open", side_effect=lambda *a, raw=raw, **k: io.BytesIO(raw)):
                with self.assertRaises(ValueError):
                    classify.classify_one(self.analysis / "hash1.jpg")

    def test_extraction_commits_before_next_model_wait_and_resumes(self):
        other = sqlite3.connect(self.path, timeout=0.1, check_same_thread=False)
        calls = []
        progress = []

        def read(path, *, target):
            # A separate writer must succeed between every pair of model calls.
            other.execute("INSERT INTO labels (media_id, field, value) VALUES (1, 'category', 'food')")
            other.commit()
            calls.append(path)
            with contextlib.closing(db.connect(self.path)) as observer:
                progress.append(pipeline.status(observer)["unfinished_runs"][0]["progress"])
            return {"parsed": EVIDENCE, "content": json.dumps(EVIDENCE)}

        try:
            with patch.object(extract, "extract_one", read), contextlib.redirect_stdout(io.StringIO()):
                result = model_batch.record(self.conn, "extract", "sample", extract.extract_all, workers=1)
                resumed = extract.extract_all(self.conn, workers=1)
            self.assertEqual(result["extracted"], 5)
            self.assertEqual(result["failed"], 0)
            self.assertEqual(resumed["targets"], 0)
            self.assertEqual(len(calls), 5)
            self.assertEqual([p["saved"] for p in progress[:2]], [0, 1])
            self.assertTrue(all(p["total"] == 5 and p["failed"] == 0 for p in progress))
            self.assertEqual(pipeline.status(self.conn)["unfinished_runs"], [])
            stored = self.conn.execute("SELECT stats_json FROM runs WHERE stage='extract'").fetchone()[0]
            self.assertEqual(json.loads(stored), result)
        finally:
            other.close()

    def test_invalid_workers(self):
        with self.assertRaisesRegex(ValueError, "at least 1"):
            extract.extract_all(self.conn, workers=0)

    def test_new_photo_at_the_same_id_stops_dispatch_and_drains_valid_replies(self):
        ready = threading.Event()
        calls = []

        def read(path, *, target):
            calls.append(path.stem)
            if path.stem == "hash1":
                with contextlib.closing(db.connect(self.path)) as other, other:
                    other.execute("UPDATE media_items SET content_hash='replacement' WHERE id=1")
            else:
                self.assertTrue(ready.wait(4))
            return {"parsed": EVIDENCE, "content": ""}

        publish = model_batch._publish

        def progress(run, total, saved, failed):
            publish(run, total, saved, failed)
            if failed:
                ready.set()

        with patch.object(extract, "extract_one", read), patch.object(model_batch, "_publish", progress), \
                self.assertRaisesRegex(ValueError, "changed"):
            model_batch.record(self.conn, "extract", "synthetic", extract.extract_all, workers=2)
        self.assertCountEqual(calls, ["hash1", "hash2"])
        self.assertEqual(list(map(tuple, self.conn.execute("SELECT media_id FROM extractions"))), [(2,)])
        issue, = pipeline.status(self.conn)["unfinished_runs"]
        self.assertEqual(issue["status"], "failed")
        self.assertEqual([issue["progress"][k] for k in ("total", "saved", "failed")], [5, 1, 1])

    def test_decision_and_extraction_batches_recheck_cache_before_send(self):
        data = {"parsed": TRIAGE, "content": "", "raw": {}}

        def new_decision(path, *, target):
            with contextlib.closing(db.connect(self.path)) as other, other:
                other.execute("INSERT INTO classifications(media_id,model,checkpoint,labels_json) VALUES(2,?,?,?)",
                              (target.storage_model, target.checkpoint, json.dumps({"category": "trip"})))
            return data

        with patch.object(classify, "classify_one", side_effect=new_decision) as reader, \
                self.assertRaisesRegex(ValueError, "changed"):
            classify.classify_all(self.conn, workers=1)
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM classifications").fetchone()[0], 7)
        self.assertEqual([r["id"] for r in extract.extraction_targets(self.conn)], [1, 3, 4, 5])

        def changed_routing(path, *, target):
            with contextlib.closing(db.connect(self.path)) as other, other:
                other.execute("UPDATE classifications SET labels_json='{}' WHERE media_id=3")
            return {"parsed": EVIDENCE, "content": ""}

        with patch.object(extract, "extract_one", side_effect=changed_routing) as vision, \
                self.assertRaisesRegex(ValueError, "changed"):
            extract.extract_all(self.conn, workers=1)
        self.assertEqual(vision.call_count, 1)
        self.assertEqual([r["id"] for r in extract.extraction_targets(self.conn)], [4, 5])

    def test_revised_cue_prevents_sending_an_unsure_photo(self):
        with self.conn:
            self.conn.executemany("INSERT INTO labels(media_id,field,value) VALUES(?,'cue:evidence_types.menu','yes')",
                                  [(1,), (2,)])

        def revise(path, *, target):
            with contextlib.closing(db.connect(self.path)) as other, other:
                other.execute("INSERT INTO labels(media_id,field,value) VALUES(2,'cue:evidence_types.menu','unsure')")
            return {"parsed": TRIAGE, "content": "", "raw": {}}

        with patch.object(classify, "classify_one", side_effect=revise) as reader, \
                self.assertRaisesRegex(ValueError, "changed"):
            classify.classify_all(self.conn, workers=1, labeled_only=True, cue="menu")
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(classify.comparison_pending(self.conn)["cues"]["menu"], 0)

    def test_caption_and_document_jobs_do_not_count_a_competing_result_as_saved(self):
        for stage, table in (("describe", "photo_descriptions"), ("read-documents", "photo_documents")):
            def compete(path, *, target, table=table):
                with contextlib.closing(db.connect(self.path)) as other, other:
                    run = other.execute("INSERT INTO runs(stage,created_by,status) VALUES('other','synthetic','ok')")
                    other.execute(f"INSERT INTO {table}(media_id,model,checkpoint,created_by,data_json,run_id) "
                                  "VALUES(1,?,?,'synthetic','{}',?)", (target.storage_model, target.checkpoint, run.lastrowid))
                return {"caption": "discard"}

            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, "changed"):
                model_batch.read_selected(self.conn, [1], 1, stage=stage, algo="synthetic", reader=compete)
            self.assertEqual(self.conn.execute(f"SELECT data_json FROM {table}").fetchone()[0], "{}")
            progress = pipeline.status(self.conn)["unfinished_runs"][0]["progress"]
            self.assertEqual((progress["saved"], progress["failed"]), (0, 1))

    def test_classification_commits_before_next_model_wait(self):
        self.conn.execute("DELETE FROM classifications")
        self.conn.commit()
        other = sqlite3.connect(self.path, timeout=0.1, check_same_thread=False)

        def read(path, *, target):
            other.execute("INSERT INTO labels (media_id, field, value) VALUES (1, 'category', 'food')")
            other.commit()
            return {"parsed": TRIAGE, "raw": {}, "content": json.dumps(TRIAGE)}

        try:
            with patch.object(classify, "classify_one", read), contextlib.redirect_stdout(io.StringIO()):
                result = classify.classify_all(self.conn, workers=1)
            self.assertEqual(result["classified"], 5)
            self.assertEqual(result["failed"], 0)
        finally:
            other.close()

    def test_cli_http_failure_resume_and_checkpoint(self):
        ModelHandler.bodies = []
        ModelHandler.unavailable = True
        server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        env = dict(os.environ, CRUMBS_DATA_DIR=str(self.root), CRUMBS_DB=str(self.path),
                   GLIMMER_URL=f"http://127.0.0.1:{server.server_port}", GLIMMER_MODEL="synthetic-fp8")
        command = [sys.executable, "-m", "crumbs.cli", "extract", "--workers", "2"]
        try:
            failed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(failed.returncode, 1, failed.stderr)
            self.assertEqual(json.loads(failed.stdout), {"targets": 5, "extracted": 0, "failed": 2, "unattempted": 3})
            issue, = pipeline.status(self.conn)["unfinished_runs"]
            self.assertEqual((issue["stage"], issue["status"]), ("extract", "failed"))
            self.assertEqual([issue["progress"][key] for key in ("total", "saved", "failed")], [5, 0, 2])
            self.assertEqual(len(ModelHandler.bodies), 4)  # two workers, one retry each
            ModelHandler.unavailable = False
            passed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(passed.returncode, 0, passed.stderr)
            self.assertEqual(json.loads(passed.stdout), {"targets": 5, "extracted": 5, "failed": 0, "unattempted": 0})
            resumed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertEqual(json.loads(resumed.stdout), {"targets": 0, "extracted": 0, "failed": 0, "unattempted": 0})
            self.assertEqual(self.conn.execute("SELECT DISTINCT checkpoint FROM extractions").fetchall()[0][0],
                             "synthetic-fp8")
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM extractions").fetchone()[0], 5)
            count = len(ModelHandler.bodies)
            checked = subprocess.check_output([*command[:3], "status"], env=dict(env, GLIMMER_MODEL="other"),
                                              text=True, timeout=15)
            self.assertEqual(len(ModelHandler.bodies), count)
            self.assertEqual(json.loads(checked)["pending"]["extract"], 0)
            self.assertEqual(json.loads(checked)["unfinished_runs"], [])
            self.assertEqual(json.loads(checked)["standalone_pending"], {"classify": 5, "extract": 5})
            for body in ModelHandler.bodies:
                self.assertEqual(body["model"], "synthetic-fp8")
                self.assertIn("json_schema", body["response_format"])
            with self.conn:
                self.conn.execute("INSERT INTO labels(media_id,field,value) VALUES(1,'category','food')")
            for name, selected in (("classify-labeled", 1), ("classify", 5), ("classify-labeled", 0)):
                run = subprocess.run([*command[:3], name], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(json.loads(run.stdout), {
                    "pending_before": selected, "classified": selected, "failed": 0, "unattempted": 0})
            self.assertEqual(len(ModelHandler.bodies), count + 6)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            ModelHandler.unavailable = False

    def test_real_http_contract_both_dialects(self):
        ModelHandler.bodies = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(config, "GLIMMER_URL", f"http://127.0.0.1:{server.server_port}"):
                for model in ("", "synthetic-fp8"):
                    with self.subTest(model=model), patch.object(config, "GLIMMER_MODEL", model):
                        image = self.analysis / "hash1.jpg"
                        self.assertEqual(extract.extract_one(image)["parsed"], EVIDENCE)
                        self.assertEqual(classify.classify_one(image)["parsed"]["category"], "food")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
