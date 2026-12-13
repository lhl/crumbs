"""Real loopback replicas, fake responses and isolated generated photos."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

from crumbs import db, model_batch, model_check, model_endpoints
from test_model_pipeline import EVIDENCE, TRIAGE


class BatchTests(TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        with self.conn:
            self.conn.execute("CREATE TABLE media_items(id INTEGER PRIMARY KEY, content_hash TEXT)")
            self.conn.executemany("INSERT INTO media_items VALUES(?,?)", [(i, str(i)) for i in range(6)])

    def test_slow_progress_and_failures_keep_stdout_for_results(self):
        rows = [{"id": n, "content_hash": str(n)} for n in (1, 2)]
        out, err = StringIO(), StringIO()

        def read(path):
            if path.stem == "2":
                raise URLError("omit")
            return {"ok": True}

        with redirect_stdout(out), redirect_stderr(err), patch.object(model_batch, "time") as clock:
            clock.monotonic.side_effect = [0, 22, 22]
            report = model_batch.process(self.conn, rows, 1, [read], lambda *_: None, "read")
            print(json.dumps(report))
        self.assertEqual(json.loads(out.getvalue()), {"read": 1, "failed": 1, "unattempted": 0})
        self.assertIn("read 1/2", err.getvalue())
        self.assertIn("servers unavailable", err.getvalue())
        self.assertNotIn("omit", err.getvalue())

    def test_outage_does_not_resubmit_uncertain_results(self):
        rows = [{"id": i, "content_hash": str(i)} for i in range(6)]
        saved, attempted = [], []

        def unavailable(path):
            attempted.append(path.stem)
            raise URLError("offline")

        def healthy(path):
            attempted.append(path.stem)
            return {"ok": True}

        report = model_batch.process(self.conn, rows, 1, [unavailable, healthy], lambda mid, data: saved.append(mid), "read")
        self.assertEqual(saved, [1, 2, 3, 4, 5])
        self.assertEqual(len(set(attempted)), len(attempted))
        self.assertEqual((report["failed"], report["unattempted"]), (1, 0))
        self.assertTrue(report["servers"][0]["unavailable"])

    def test_fast_replica_keeps_working_while_first_one_blocks(self):
        rows = [{"id": i, "content_hash": str(i)} for i in range(6)]
        order, ready = [], threading.Event()

        def slow(path):
            if not ready.wait(3):
                raise TimeoutError()
            return {"ok": True}

        def save(mid, data):
            order.append(mid)
            if len(order) == 5:
                ready.set()

        stats = model_batch.process(self.conn, rows, 2, [slow, lambda path: {"ok": True}], save, "read")
        self.assertEqual(order, [1, 2, 3, 4, 5, 0])
        self.assertEqual(stats["read"], 6)

    def test_defaults_and_remote_guards(self):
        role = "CRUMBS_DECISION_REPLICAS"
        with patch.dict(os.environ, {}, clear=True):
            os.environ[role] = '[{"base_url":"https://secondary.invalid"}]'
            with self.assertRaisesRegex(ValueError, "ALLOW_REMOTE_MODELS"):
                model_endpoints.batch_targets("decision")
            os.environ.update(CRUMBS_MODEL_PROFILE="shisa", SHISA_API_KEY="synthetic", CRUMBS_ALLOW_REMOTE_MODELS="1")
            primary, extra = model_endpoints.batch_targets("decision")
            self.assertEqual(primary.key(), "synthetic")
            self.assertIsNone(extra.key())
            self.assertEqual((primary.provider, primary.model), (extra.provider, extra.model))
            for invalid in (
                    "bad", "{}", "[null]", '[{"base_url":"http://bad.invalid","api_key_env":"PRIVATE"}]',
                    '[{"base_url":"http://[bad"}]', '[{"base_url":"https://server.invalid:99999"}]',
                    '[{"base_url":"https://server.invalid?token=omit"}]',
                    '[{"base_url":"http://localhost","model":"malformed"}]',
                    '[{"base_url":"https://omit@server.invalid"}]', json.dumps([{"base_url": primary.base_url}])):
                os.environ[role] = invalid
                with self.subTest(invalid=invalid), self.assertRaises(ValueError) as result:
                    model_endpoints.batch_targets("decision")
                self.assertNotIn("omit", str(result.exception))

    def make_server(self):
        class Server(BaseHTTPRequestHandler):
            auth = []
            down = False

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.auth.append(self.headers.get("Authorization"))
                if self.down:
                    self.send_error(401, "Denied")
                    return
                record = TRIAGE if request["max_tokens"] == 8192 else EVIDENCE
                body = json.dumps({"choices": [{"message": {"content": json.dumps(record)}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Server))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        return Server, f"http://127.0.0.1:{server.server_port}"

    def test_cli_typed_replicas_and_replay(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        analysis = tmp / "analysis"
        analysis.mkdir()
        store = tmp / "test.db"
        c = db.connect(store)
        self.addCleanup(c.close)
        db.init_schema(c)
        with c:
            c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES ('photos','sample','sample')")
            for i in range(8):
                c.execute("INSERT INTO media_items(content_hash,source_path,rel_path,import_id) "
                          "VALUES (?,'sample','sample',1)", (str(i),))
                (analysis / f"{i}.jpg").write_bytes(b"fake input")
        first, primary = self.make_server()
        other, extra = self.make_server()
        env = dict(os.environ, CRUMBS_DATA_DIR=str(tmp), CRUMBS_DB=str(store), FIXTURE_KEY="synthetic",
                   CRUMBS_MODEL_PROFILE="local", CRUMBS_ALLOW_REMOTE_MODELS="0")
        env.pop("CRUMBS_PRODUCTION_MODEL", None)
        for role in ("DECISION", "VISION"):
            prefix = f"CRUMBS_{role}_"
            env[prefix + "BASE_URL"] = primary
            env[prefix + "MODEL"] = "shared"
            env[prefix + "API_KEY_ENV"] = "FIXTURE_KEY"
            env[prefix + "PROVIDER"] = "openai"
            env[prefix + "REPLICAS"] = json.dumps([{"base_url": extra}])

        def invoke(command, code=0):
            result = subprocess.run([sys.executable, "-m", "crumbs.cli", command, "--workers", "2"],
                                    env=env, text=True, capture_output=True, timeout=12)
            self.assertEqual(result.returncode, code, result.stderr)
            for hidden in ("synthetic", primary, extra):
                self.assertNotIn(hidden, result.stdout + result.stderr)

        first.down = True
        invoke("classify", 1)
        self.assertTrue(0 < len(first.auth) <= 2)
        self.assertEqual(len(first.auth) + len(other.auth), 8)
        first.down = False
        invoke("classify")
        first.auth.clear()
        other.auth.clear()
        invoke("extract")
        invoke("extract")
        invoke("classify")
        self.assertEqual(len(first.auth) + len(other.auth), 8)
        self.assertEqual(set(first.auth), {"Bearer synthetic"})
        self.assertEqual(set(other.auth), {None})
        for table in ("classifications", "extractions"):
            self.assertEqual(tuple(c.execute(f"SELECT count(*), min(model), max(checkpoint) FROM {table}").fetchone()),
                             (8, "shared", "shared"))
            stage = "classify" if table == "classifications" else "extract"
            result = c.execute(f"""SELECT r.stage,m.created_by,count(*)
                                   FROM {table} m JOIN runs r ON r.id=m.run_id
                                   GROUP BY r.stage,m.created_by""").fetchall()
            self.assertEqual([tuple(row) for row in result], [(stage, stage + "-v1", 8)])
        # Partial results still point to the interrupted batch after a successful resume.
        self.assertEqual({r[0] for r in c.execute("SELECT r.status FROM classifications m JOIN runs r ON r.id=m.run_id")},
                         {"failed", "ok"})

    def test_only_additional_targets_get_replica_card(self):
        primary = model_endpoints.Endpoint("http://localhost/v1", "shared", "openai")
        replica = model_endpoints.Endpoint("http://localhost:8080/v1", "shared", "openai")
        servers = {"decision": (primary, replica), "vision": (primary, replica)}
        with patch("crumbs.classify.classify_one", return_value={"parsed": TRIAGE}) as classify, \
                patch("crumbs.extract.extract_one", return_value={"parsed": EVIDENCE}) as extract:
            self.assertEqual(model_check._replicas(servers, "menu"), {
                "decision_server_2": True, "vision_server_2": False})
        for command in (classify, extract):
            command.assert_called_once_with("menu", target=replica)
