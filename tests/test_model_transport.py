"""Transient model failures and safe diagnostics in both HTTP clients."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import sys
from threading import Thread
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

import httpx

from crumbs import decision, model_endpoints as models


class TransportTests(TestCase):
    def test_chat_retries_one_failed_request_but_never_the_health_probe(self):
        target = models.Endpoint("http://localhost/v1", "synthetic", "openai")
        response = BytesIO(b'{"choices":[{"message":{"content":"complete"}}]}')
        error = HTTPError("private-url", 503, "private-text", {"Retry-After": "2"}, None)
        with patch.object(models.time, "sleep") as pause, patch.object(
            models.urllib.request.OpenerDirector, "open", side_effect=[error, response]
        ) as send:
            self.assertTrue(models.chat(target, {"messages": []}, 10)["choices"])
            pause.assert_called_once_with(2)
            self.assertEqual(send.call_args_list[0], send.call_args_list[1])
        with patch.object(models.urllib.request.OpenerDirector, "open", side_effect=error) as send:
            with self.assertRaises(HTTPError):
                models.models(target, 1)
            self.assertEqual(send.call_count, 1)

    def test_retry_limits_and_redaction(self):
        self.assertEqual(models.retry_delay(502, {}), 1)
        self.assertEqual(models.retry_delay(429, {"Retry-After": "10"}), 10)
        for code, value in [(429, None), (429, "30"), (503, "tomorrow"), (401, "1"), (403, "1"),
                            (400, "0"), (307, "1"), (504, "-3")]:
            self.assertIsNone(models.retry_delay(code, {"Retry-After": value}))
        for error in (FileNotFoundError("private-file"), URLError("private-host"),
                      ValueError("private-response"), HTTPError("private-url", 401, "private", {}, None)):
            self.assertNotIn("private", str(models.failure(error)))
        status = RuntimeError("private details")
        status.status = 429
        safe = models.ModelRequestError(status)
        self.assertEqual(models.failure(safe), ("HTTP 429", True))
        self.assertNotIn("private", str(safe))

    def test_decision_transport_replays_only_the_failed_subrequest(self):
        bodies = []
        codes = iter([200, 503, 200, 401])

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(next(codes))
                self.send_header("Retry-After", "0")
                self.end_headers()

        target = models.Endpoint("http://localhost/v1", "synthetic", "shisa-de")
        sdk = MagicMock()
        with patch.dict(sys.modules, {"shisa_de": sdk}):
            decision.client(target)
        transport = sdk.DecisionModel.call_args.kwargs["transport"]
        with HTTPServer(("127.0.0.1", 0), Handler) as server, httpx.Client(transport=transport) as client:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/v1/completions"
                for i, code in enumerate((200, 200, 401)):
                    self.assertEqual(client.post(url, json={"read": i}).status_code, code)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(len(bodies), 4)
        self.assertEqual(bodies[1], bodies[2])
        self.assertNotEqual(bodies[0], bodies[1])
