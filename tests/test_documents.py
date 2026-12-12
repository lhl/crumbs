"""Bounded typed document reads. No browser, keys or network required."""

import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import document_check, documents, model_endpoints as models
from test_descriptions import SERVER, completion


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
