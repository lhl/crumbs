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

from crumbs import api, db, label_server, netguard, status


def _conn(path):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    return conn


class _Server:
    def __init__(self, handler, server_cls=api.ThreadingHTTPServer):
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
        self.srv = _Server(api.make_handler(self.conn))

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
