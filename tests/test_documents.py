"""Bounded typed document reads. No browser, keys or network required."""

from contextlib import redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import document_check, documents, model_endpoints as models, pipeline
from crumbs.sources import removal
from test_descriptions import SERVER, completion
from test_places import _store


BLANK = dict.fromkeys(documents.Reading.model_fields)
FLIGHT = BLANK | dict(kind="boarding_pass", origin="JFK", destination="LHR", service="ZZ 42",
                      date_text="2025-01-09", time="14:12")


class DocumentTests(TestCase):
    def test_no_guess_for_nonunique_or_impossible_dates(self):
        for value in (None, "Jan 9", "01/09/25", "09.01.2025", "25 APR", "01/02/2025",
                      "2025-01/09", "2025-13-01", "2025-02-29", "2025-03-01 10:00"):
            self.assertIsNone(documents.printed_day(value), value)
        for value in ("09 Jan 2025", "JANUARY 9, 2025", "2025-01-09", "2025/1/9", "2025年1月9日"):
            self.assertEqual(documents.printed_day(value), "2025-01-09")
        item = documents.Reading.model_validate(FLIGHT | {"date_text": "01/09/25"}).fields()
        self.assertIsNone(item["date"])
        self.assertNotIn("date_text", item)

    def test_reject_extra_or_inapplicable_fields_and_invalid_intervals(self):
        for fields in [
            {"passenger": "omit"}, {"business": "unlikely"}, {"kind": "other"},
            {"kind": "receipt", "currency": "USD"}, {"kind": "train_ticket", "service": "12345"},
            {"kind": "receipt", "total": 14}, {"kind": "receipt", "total": "-1.2"},
            {"kind": "receipt", "business": "Merchant\nSecond line"},
            {"kind": "receipt", "business": "Name@Account"},
            {"kind": "lodging_confirmation", "business": "Guest Example"},
            {"kind": "lodging_confirmation", "date_text": "2025-03-01", "checkout_text": "2025-02-28"},
            {"kind": "boarding_pass", "origin": "London"}, {"kind": "boarding_pass", "time": "24:00"},
            {"kind": "boarding_pass", "checkout_text": "2025-03-01"},
            {"kind": "boarding_pass", "service": "ZZ 12345678"},
            {"kind": "train_ticket", "total": "1.12"},
        ]:
            with self.assertRaises(ValueError):
                documents.Reading.model_validate(BLANK | fields).fields()
        self.assertEqual(documents.Reading.model_validate(
            BLANK | dict(kind="receipt", total="13,210")).fields()["total"], "13210")
        self.assertEqual(documents.Reading.model_validate(FLIGHT | {"service": "1Z 7"}).service, "1Z 7")

    @patch("crumbs.documents.model_image", return_value="generated")
    def test_requires_complete_reply_and_uses_selected_endpoint(self, image):
        with patch.object(models, "chat", return_value=completion("```json\n" + json.dumps(FLIGHT) + "\n```")) as chat:
            value = documents.read_one(None, target=SERVER)
            self.assertEqual((value["date"], value["time"]), ("2025-01-09", "14:12"))
            image.assert_called_once_with(None, SERVER)
            self.assertIs(chat.call_args.args[0], SERVER)
        for resp in (completion(json.dumps(FLIGHT), reason="length"), completion("{}"), completion(None)):
            with patch.object(models, "chat", return_value=resp), self.assertRaises(ValueError):
                documents.read_one(None, target=SERVER)

    @patch("crumbs.document_check._draw")
    def test_check_only_reports_field_names_and_safe_failures(self, draw):
        with patch.object(models, "endpoint", return_value=SERVER), patch.object(documents, "read_one",
                side_effect=[{"service": "omit"}, TimeoutError("omit")]):
            result = document_check.check()
        self.assertFalse(result["ready"])
        self.assertEqual(result["passed"], 0)
        self.assertEqual(draw.call_count, 2)
        self.assertNotIn("omit", str(result))


class DocumentBatchTests(TestCase):
    def setUp(self):
        self.c = _store()
        self.addCleanup(self.c.close)
        self.enterContext(patch.object(models, "batch_targets", return_value=(SERVER,)))
        self.active = self.enterContext(patch.object(models, "endpoint", return_value=SERVER))
        self.image = self.enterContext(patch.object(documents, "model_image", return_value="generated"))
        self.receipt = BLANK | dict(kind="receipt", business="Private Cafe", total="43.67", currency="USD")
        self.chat = self.enterContext(patch.object(models, "chat", return_value=completion(json.dumps(self.receipt))))

    def test_unknown_ids_or_whole_store_are_refused_before_image_access(self):
        for values in ([], ["all"], ["all", "1"], ["3", "1"], ["0"], ["-1"], ["9223372036854775808"]):
            with self.assertRaises(ValueError):
                documents.read(self.c, values)
        self.image.assert_not_called()
        self.chat.assert_not_called()

    def test_private_fields_require_a_selected_photo_and_matching_model(self):
        c = self.c
        before = dict(c.execute("SELECT * FROM revisions"))
        result = documents.read(c, ["1", "1"])
        self.assertEqual(result["read"], 1)
        self.assertEqual(documents.read(c, ["1"])["cached"], 1)
        self.chat.assert_called_once()
        stats = documents.report(c)
        self.assertEqual(stats["kinds"], {"receipt": 1})
        for text in ("43.67", "Private Cafe"):
            self.assertNotIn(text, json.dumps([result, stats]))
            self.assertNotIn(text, str([tuple(r) for r in c.execute("SELECT * FROM runs")]))
        self.assertEqual(documents.report(c, 1)["fields"]["total"], "43.67")
        self.assertEqual(documents.report(c, 1)["provenance"], "inferred")
        after = dict(c.execute("SELECT * FROM revisions"))
        self.assertEqual([k for k in after if before[k] != after[k]], ["photo_documents"])
        self.active.return_value = models.Endpoint("http://localhost/v1", "other", "openai")
        self.assertEqual(documents.report(c)["readings"], 0)
        with self.assertRaises(LookupError):
            documents.report(c, 1)

    def test_resume_keeps_private_fields_out_of_failure_and_removal_reports(self):
        c = self.c
        self.chat.side_effect = [completion(json.dumps(FLIGHT)), completion('{"private":"omit"}')]
        with redirect_stdout(StringIO()) as output, self.assertRaisesRegex(ValueError, "incomplete"):
            documents.read(c, ["1", "2"], workers=1)
        self.assertNotIn("omit", output.getvalue())
        self.chat.side_effect = None
        self.assertEqual(documents.read(c, ["1", "2"])["read"], 1)
        self.assertEqual(self.chat.call_count, 3)
        pipeline.run(c, inference=False)
        self.assertEqual(self.chat.call_count, 3)
        plan = removal.remove(c, 1)
        self.assertEqual(plan["effects"]["photo_outputs"]["photo_documents"], 2)
        self.assertNotIn("Private Cafe", json.dumps(plan))
        removal.remove(c, 1, plan["confirmation"])
        self.assertEqual(documents.report(c)["readings"], 0)

    def test_owner_page_keeps_amounts_and_raw_payloads_out(self):
        c = self.c
        documents.read(c, ["1", "2"], workers=1)
        with patch.object(documents, "PAGE", 1):
            first = documents.page(c, {})
            second = documents.page(c, {"offset": [str(first["next"])]})
        self.assertEqual(first["readings"], 2)
        self.assertEqual((first["previous"], second["previous"], second["next"]), (None, 0, None))
        self.assertEqual([page["items"][0]["media_id"] for page in (first, second)], [2, 1])
        self.assertEqual(first["items"][0]["fields"]["business"], "Private Cafe")
        for text in ("43.67", "USD", "total", "currency", "data_json", "source_path", "content_hash"):
            self.assertNotIn(text, json.dumps(first))
        self.active.return_value = models.Endpoint("http://localhost/v1", "other", "openai")
        self.assertEqual(documents.page(c, {})["items"], [])
