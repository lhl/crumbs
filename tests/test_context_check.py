"""No owner data or model server required for the context sizing contract."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from crumbs import agent, cli, config, model_endpoints


class ContextTests(unittest.TestCase):
    def test_planner_budgets_and_skip_oversized_prefill(self):
        sizes = iter([2100, 3500, 6000, 9000])
        counts = []
        requests = []

        def send(target, route, timeout, body=None):
            self.assertTrue(target.local)
            if route == "/props":
                self.assertEqual(target.base_url, config.GLIMMER_URL)
                return {"default_generation_settings": {"n_ctx": 8192}}
            self.assertTrue(target.base_url.endswith("/v1"))
            self.assertEqual(body["messages"][0]["content"], agent.SYSTEM)
            self.assertEqual(body["tools"], agent.tool_specs(True, True))
            if route == "/chat/completions/input_tokens":
                counts.append(body)
                self.assertEqual(body["max_tokens"], agent.MAX_TOKENS)
                return {"input_tokens": next(sizes)}
            self.assertEqual(route, "/chat/completions")
            requests.append(body)
            self.assertEqual(body, {**counts[-1], "max_tokens": 1, "cache_prompt": False})
            n = [2100, 3500, 6000][len(requests) - 1]
            return {"choices": [{"message": {"content": "ignored"}}], "usage": {"prompt_tokens": n},
                    "timings": {"prompt_n": n, "prompt_ms": 500.5}}

        output = StringIO()
        with patch("crumbs.db.connect", side_effect=AssertionError("opened archive")), \
                patch.object(model_endpoints, "_json_request", side_effect=send), redirect_stdout(output):
            self.assertEqual(cli.main(["check-context"]), 0)
        self.assertEqual((len(counts), len(requests)), (4, 3))
        self.assertNotIn("ignored", output.getvalue())
        report = json.loads(output.getvalue())
        self.assertEqual(report["context_tokens"], 8192)
        self.assertEqual(report["answer_tokens"], agent.MAX_TOKENS)
        cases = report["cases"]
        self.assertTrue(cases["six_moments"]["fits_with_answer"])
        self.assertFalse(cases["full_day"]["fits_with_answer"])
        self.assertEqual(cases["full_day"]["prefill_tokens"], 6000)
        self.assertEqual(cases["four_days"]["moments"], agent.MAX_MOMENTS * 4)
        self.assertNotIn("request_s", cases["four_days"])
        day = json.loads(counts[-1]["messages"][-1]["content"])
        self.assertEqual(len(day["moments"]), agent.MAX_MOMENTS)
        self.assertIn("Cedar soup (read_on_menu)", day["moments"][0]["dishes"])

    def test_loopback_llama_only(self):
        for profile, url, model in (("local", "http://example.invalid", ""),
                                    ("shisa", "http://127.0.0.1", ""),
                                    ("local", "http://127.0.0.1", "custom")):
            with self.subTest(profile=profile, url=url, model=model), \
                    patch.dict(os.environ, CRUMBS_MODEL_PROFILE=profile, CRUMBS_ALLOW_REMOTE_MODELS="1"), \
                    patch.multiple(config, GLIMMER_URL=url, GLIMMER_MODEL=model), \
                    patch.object(model_endpoints, "_json_request") as send, \
                    redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit):
                cli.main(["check-context"])
            send.assert_not_called()
            self.assertIn("loopback", err.getvalue())
            self.assertNotIn(url, err.getvalue())

    def test_invalid_context_is_not_reported_as_success(self):
        with patch.object(model_endpoints, "_json_request",
                          return_value={"default_generation_settings": {"n_ctx": True}}) as send, \
                redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            cli.main(["check-context"])
        self.assertEqual(send.call_count, 1)

    def test_token_count_disagreement_leaves_capacity_unknown(self):
        responses = [
            {"default_generation_settings": {"n_ctx": 8192}},
            {"input_tokens": 2000},
            {"choices": [{"message": {"content": "ignored"}}], "usage": {"prompt_tokens": 1500}},
            *[{"input_tokens": 8192}] * 3,
        ]
        with patch.object(model_endpoints, "_json_request", side_effect=responses), redirect_stdout(StringIO()) as out:
            self.assertEqual(cli.main(["check-context"]), 0)
        cases = json.loads(out.getvalue())["cases"]
        self.assertIsNone(cases["question"]["fits_with_answer"])
        self.assertEqual(cases["six_moments"]["remaining_tokens"], 0)
        self.assertNotIn("used_tokens", cases["six_moments"])

    def test_server_errors_identify_the_case_without_provider_details(self):
        responses = [
            {"default_generation_settings": {"n_ctx": 8192}},
            {"input_tokens": 2000},
            {"choices": [{"message": {"content": "ignored"}}], "usage": {"prompt_tokens": 2000}},
            HTTPError("private-address", 400, "private-template", {}, None),
        ]
        with patch.object(model_endpoints, "_json_request", side_effect=responses), \
                redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit):
            cli.main(["check-context"])
        self.assertIn("six_moments token count (HTTP 400)", err.getvalue())
        self.assertNotIn("private", err.getvalue())
