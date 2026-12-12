"""Synthetic profile checks must never read a configured archive."""
import contextlib
import io
import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import cli, model_check


def classification(case):
    return {"parsed": {"category": "unknown", "evidence_types": [] if case == "blank" else [case]}}


def extraction(case):
    text, dish = model_check.CASES[case]
    return {"parsed": {"visible_text": text, "cannot_determine": not text,
                       "place_name_candidates": [{"name": text.splitlines()[0]}] if text else [],
                       "dish_candidates": [{"name": dish, "basis": "read_on_" + case}] if dish else []}}


class CheckTests(TestCase):
    def test_cli_exercises_only_temporary_inputs(self):
        cases = list(model_check.CASES)
        replies = [{"status": "answered", "answer": "2025-04-17 [v1]", "evidence": {"visits": [1]},
                    "agent": {"trace": [{"step": "tool", "tool": "search_dishes"}],
                              "used": True, "grounding": {"cited": [1]}}},
                   {"status": "unknown", "results": [], "agent": {
                       "trace": [{"step": "tool", "tool": "visits_at_place"}], "used": True}}]
        output = io.StringIO()
        with patch("crumbs.db.connect", side_effect=AssertionError("accessed real store")), \
                patch.object(model_check, "_draw"), \
                patch("crumbs.classify.classify_one", side_effect=map(classification, cases)), \
                patch("crumbs.extract.extract_one", side_effect=map(extraction, cases)), \
                patch("crumbs.agent.run_agent", side_effect=replies), contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["check-models"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["passed"], 15)
        self.assertEqual(report["total"], report["passed"])

    def test_bad_routing_and_missing_abstention_fail_independently(self):
        with patch("crumbs.classify.classify_one", return_value=classification("menu")), \
                patch("crumbs.extract.extract_one", return_value=extraction("menu")):
            result = model_check._read("blank", None)
        self.assertEqual(result["checks"], {"routing": False, "abstention": False})

    def test_exceptions_cannot_print_provider_response(self):
        message = io.StringIO()
        with patch("crumbs.model_check.check", side_effect=ValueError("synthetic-private-body")), \
                contextlib.redirect_stderr(message), self.assertRaises(SystemExit):
            cli.main(["check-models"])
        self.assertNotIn("synthetic-private-body", message.getvalue())
