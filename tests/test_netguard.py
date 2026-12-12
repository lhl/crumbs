"""Browser-attack guards for the tokenless loopback API and the labeler (BUG-17/18/19)."""
import http.client
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from asgi_server import LiveServer
from crumbs import api, db, label_server, netguard, status


def _conn(path):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    return conn


class _Server:
    def __init__(self, handler, server_cls=None):
        self.api = None
        if server_cls is None:
            self.api = LiveServer(handler)
            self.port = self.api.server_port
            return
        self.server = server_cls(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_port

    def request(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def close(self):
        if self.api:
            return self.api.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class TokenlessApiGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.conn = _conn(Path(self.temp.name) / "synthetic.db")
        offline = {"state": "offline", "ok": False, "model": None, "latency_ms": None, "checked_at": "x"}
        self.patches = [patch.dict(os.environ, {"CRUMBS_API_TOKEN": "", "CRUMBS_AGENT_TOKEN": "", "CRUMBS_CORS_ORIGINS": ""}),
                        patch.object(api, "glimmer_status", return_value=offline)]
        for p in self.patches:
            p.start()
        self.srv = _Server(api.create_app(self.conn))

    def tearDown(self):
        self.srv.close()
        for p in reversed(self.patches):
            p.stop()
        self.conn.close()
        self.temp.cleanup()

    def test_foreign_page_cannot_read(self):
        r, _ = self.srv.request("GET", "/v1/search", {"Origin": "http://synthetic-site.invalid"})
        self.assertEqual(r.status, 403)
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))

    def test_only_local_owner_can_send_an_export(self):
        path = "/v1/imports/file?source=calendar"
        headers = {"Content-Type": "application/octet-stream"}
        for origin in ("https://untrusted.invalid", "null"):
            res, _ = self.srv.request("POST", path, {**headers, "Origin": origin}, b"omit")
            self.assertEqual(res.status, 403)
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
        res, _ = self.srv.request("OPTIONS", path, {"Origin": "http://localhost:5173"})
        self.assertIn("X-Crumbs-Confirm", res.getheader("Access-Control-Allow-Headers"))
        res, _ = self.srv.request("POST", path, {"Content-Type": "text/plain"}, b"omit")
        self.assertEqual(res.status, 415)

    def test_local_page_reads_with_echoed_origin(self):
        r, body = self.srv.request("GET", "/v1/search", {"Origin": "http://127.0.0.1:5173"})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "http://127.0.0.1:5173")
        self.assertEqual(json.loads(body), {"results": []})

    def test_dns_rebinding_host_is_refused(self):
        r, _ = self.srv.request("GET", "/v1/health", {"Host": "rebind.synthetic.invalid:8770"})
        self.assertEqual(r.status, 403)

    def test_configured_extra_origin_is_allowed(self):
        with patch.dict(os.environ, {"CRUMBS_CORS_ORIGINS": "http://synthetic-ui.invalid:5173"}):
            r, _ = self.srv.request("GET", "/v1/search", {"Origin": "http://synthetic-ui.invalid:5173"})
        self.assertEqual(r.status, 200)

    def test_text_plain_write_is_refused(self):
        r, _ = self.srv.request("POST", "/v1/current", {"Content-Type": "text/plain"}, b'{"lat": 1, "lon": 2}')
        self.assertEqual(r.status, 415)

    def test_current_location_is_validated(self):
        for body in (b"{}", b'{"lat": true, "lon": 2}', b'{"lat": 1, "lon": 2, "accuracy_m": -1}',
                     b'{"lat": "x", "lon": 2}', b'{"lat": 91, "lon": 2}', b"[1, 2]"):
            with self.subTest(body=body):
                r, _ = self.srv.request("POST", "/v1/current", {"Content-Type": "application/json"}, body)
                self.assertEqual(r.status, 400)
        r, _ = self.srv.request("POST", "/v1/current", {"Content-Type": "application/json"}, b'{"lat": 1, "lon": 2}')
        self.assertEqual(r.status, 200)

    def test_health_reports_glimmer_state(self):
        r, body = self.srv.request("GET", "/v1/health")
        self.assertEqual(json.loads(body)["glimmer"]["state"], "offline")

    def test_preview_size_is_validated(self):
        r, _ = self.srv.request("GET", "/v1/media/1/preview?size=huge")
        self.assertEqual(r.status, 400)


class LabelerGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.conn = _conn(Path(self.temp.name) / "synthetic.db")

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def test_preview_disconnects_close_quietly_without_masking_other_errors(self):
        cls = label_server.make_handler(self.conn)
        handler = cls.__new__(cls)
        for exc in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            handler.close_connection = False
            with patch.object(label_server.BaseHTTPRequestHandler, "handle_one_request", side_effect=exc):
                handler.handle_one_request()
            self.assertTrue(handler.close_connection)
        with patch.object(label_server.BaseHTTPRequestHandler, "handle_one_request", side_effect=OSError), \
                self.assertRaises(OSError):
            handler.handle_one_request()

    def test_loopback_bind_has_no_token_but_refuses_foreign_pages(self):
        self.assertIsNone(label_server.label_token("127.0.0.1"))
        srv = _Server(label_server.make_handler(self.conn), label_server.HTTPServer)
        try:
            self.assertEqual(srv.request("GET", "/")[0].status, 200)
            self.assertEqual(srv.request("GET", "/", {"Origin": "http://synthetic-site.invalid"})[0].status, 403)
            r, _ = srv.request("POST", "/api/label", {"Content-Type": "text/plain"}, b"{}")
            self.assertEqual(r.status, 415)
        finally:
            srv.close()

    def test_queue_applies_new_labels_exclusions_and_reclassifications(self):
        from synth import finish_photos

        c = self.conn
        with c:
            c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES ('photos','test','test')")
            for i, kind in enumerate(("personal", "unknown", "food"), 1):
                c.execute("INSERT INTO media_items(content_hash,source_path,rel_path,import_id) "
                          "VALUES (?,'test','test',1)", (str(i),))
                c.execute("INSERT INTO classifications(media_id,model,checkpoint,labels_json) "
                          "VALUES (?,'muse-glimmer-30b','test',?)", (i, json.dumps({"category": kind})))
            finish_photos(c)
        srv = _Server(label_server.make_handler(c), label_server.HTTPServer)
        self.addCleanup(srv.close)

        def next_id(params=""):
            r, raw = srv.request("GET", "/api/next" + params)
            self.assertEqual(r.status, 200)
            return (json.loads(raw)["item"] or {}).get("media_id")

        self.assertEqual(next_id(), 3)
        self.assertEqual(next_id("?exclude=3"), 2)
        self.assertIsNone(next_id("?exclude=1,2,3"))
        with c:
            c.execute("INSERT INTO labels(media_id,field,value) VALUES (3,'category','food')")
        self.assertEqual(next_id(), 2)
        with c:
            c.execute("UPDATE classifications SET labels_json=? WHERE media_id=1", (json.dumps({"category": "food"}),))
        self.assertEqual(next_id(), 1)

    def test_labels_are_validated_atomic_revisable_and_private(self):
        from crumbs import config, labels, score
        from test_ask_review import build_store

        build_store(self.conn)
        srv = _Server(label_server.make_handler(self.conn), label_server.HTTPServer)
        self.addCleanup(srv.close)
        headers = {"Content-Type": "application/json"}

        def post(**changes):
            data = {"media_id": 1, "revision": 0, "category": "food", **changes}
            return srv.request("POST", "/api/label", headers, json.dumps(data).encode())[0].status

        for invalid in ({"media_id": True}, {"revision": False}, {"category": "unknown"}, {"dishes": "x"},
                        {"evidence": [{}]}, {"place": "x"*251}, {"media_id": 2**70}):
            self.assertEqual(post(**invalid), 400)
        self.assertEqual(post(media_id=99), 404)
        self.assertEqual(srv.request("POST", "/api/label", headers, b"x" * 65537)[0].status, 413)
        self.assertEqual(srv.request("POST", "/api/label", headers, b"[")[0].status, 400)
        self.conn.execute("CREATE TRIGGER interrupt BEFORE INSERT ON labels WHEN NEW.field='dish' "
                          "BEGIN SELECT RAISE(ABORT,'break'); END")
        self.assertEqual(post(dishes=["soup"]), 503)
        self.assertEqual(labels.read(self.conn, 1)["revision"], 0)
        self.conn.execute("DROP TRIGGER interrupt")
        self.assertEqual(post(evidence=["Dish", "dish"], dishes=["soup"], place="Tea"), 200)
        self.assertEqual(post(), 409)
        r, raw = srv.request("GET", "/api/item/1")
        self.assertIn("no-store", r.getheader("Cache-Control"))
        self.assertNotIn(b"hash1", raw)
        self.assertNotIn(b"synthetic.jpg", raw)
        item = json.loads(raw)["item"]
        self.assertEqual(item["user_dishes"], ["soup"])
        self.assertEqual(item["user_evidence"], ["dish"])
        self.assertEqual(item["user_place"], "Tea")
        self.assertEqual(post(revision=item["revision"]), 200)
        self.assertEqual(score.latest_labels(self.conn)[1], {"category": ["food"]})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0], 5)
        root = Path(self.temp.name)
        (root / "hash1.jpg").write_bytes(b"do not serve")
        with patch.object(config, "DATA_DIR", root), patch.object(config, "ANALYSIS_DIR", root):
            for path in ("/img/1.jpg", "/img/99.jpg", "/img/abc", "/api/item/x"):
                r, raw = srv.request("GET", path)
                self.assertEqual(r.status, 404)
                self.assertNotIn(b"do not serve", raw)
            (root / "previews/hash1.jpg").write_bytes(b"stripped")
            r, raw = srv.request("GET", "/img/1.jpg")
            self.assertEqual(r.status, 404)
            Image.new("RGB", (4, 4)).save(root / "previews/hash1.jpg")
            r, raw = srv.request("GET", "/img/1.jpg")
            self.assertEqual(raw, (root / "previews/hash1.jpg").read_bytes())
            self.assertIn("no-store", r.getheader("Cache-Control"))
        with self.assertRaises(ValueError):
            label_server.serve("0.0.0.0", token=" ")


    def test_lan_bind_requires_token_then_cookie(self):
        with patch.dict(os.environ, {"CRUMBS_LABEL_TOKEN": ""}):
            token = label_server.label_token("0.0.0.0")
        self.assertTrue(token)
        srv = _Server(label_server.make_handler(self.conn, token), label_server.HTTPServer)
        try:
            self.assertEqual(srv.request("GET", "/")[0].status, 401)
            self.assertEqual(srv.request("GET", "/?token=wrong")[0].status, 401)
            r, _ = srv.request("GET", f"/?token={token}")
            self.assertEqual(r.status, 200)
            cookie = r.getheader("Set-Cookie").split(";")[0]
            self.assertEqual(srv.request("GET", "/api/next", {"Cookie": cookie})[0].status, 200)
        finally:
            srv.close()


class GlimmerProbeTests(unittest.TestCase):
    def test_unreachable_server_is_offline(self):
        out = status.probe_glimmer("http://127.0.0.1:9", timeout=0.5)
        self.assertEqual((out["state"], out["ok"]), ("offline", False))

    def test_origin_rules(self):
        self.assertTrue(netguard.origin_allowed(None, False))
        self.assertTrue(netguard.origin_allowed("http://localhost:5173", False))
        self.assertFalse(netguard.origin_allowed("http://synthetic-site.invalid", False))
        self.assertTrue(netguard.origin_allowed("http://synthetic-site.invalid", True))


if __name__ == "__main__":
    unittest.main()
