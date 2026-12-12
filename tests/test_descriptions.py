"""Generated descriptions and bounded opt-in. No network or archive access."""
from contextlib import redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import descriptions as desc, model_endpoints as models
from test_places import _store

SERVER = models.Endpoint("http://localhost/v1", "example", "openai")
EMPTY = dict.fromkeys(desc.Description.model_fields)
MENU = dict(EMPTY, caption="A printed menu lists two dishes.", subjects=["document_screenshot"],
            text_present=True, text_kinds=["menu"], privacy_cues=[])
TRAIN = dict(EMPTY, caption="A train arrives.", subjects=["transport", "people"], text_present=True,
             transport=["train"], service_number="EX 42", privacy_cues=["people", "faces"])


def completion(value, reason="stop"):
    return {"choices": [{"finish_reason": reason, "message": {"content": value}}]}


class DescriptionTests(TestCase):
    def setUp(self):
        self.c = _store()
        self.addCleanup(self.c.close)
        self.servers = self.enterContext(patch.object(models, "batch_targets", return_value=(SERVER,)))
        self.image = self.enterContext(patch.object(desc, "model_image", return_value="generated"))
        self.chat = self.enterContext(patch.object(models, "chat", return_value=completion(json.dumps(MENU))))

    def test_subjects_and_caption_use_one_request_per_new_photo(self):
        production = "SELECT * FROM revisions WHERE dataset!='photo_descriptions'"
        before = list(self.c.execute(production))
        result = desc.describe(self.c, ["1", "1"])
        self.assertEqual(result["selected"], 1)
        self.assertEqual(result["descriptions"][1], MENU)
        self.chat.assert_called_once()
        self.servers.assert_called_once_with("vision")
        self.image.assert_called_once()
        self.assertIs(self.image.call_args.args[1], SERVER)
        self.assertEqual(desc.describe(self.c, ["1"])["cached"], 1)
        self.chat.assert_called_once()
        self.chat.return_value = completion("```json\n" + json.dumps(TRAIN) + "\n```")
        self.assertEqual(desc.describe(self.c, ["all"])["described"], 1)
        self.assertEqual(desc.describe(self.c, ["2"])["descriptions"][2], TRAIN)
        self.assertEqual(self.chat.call_count, 2)
        self.assertEqual(self.c.execute("SELECT count(*) FROM runs WHERE stage='describe' AND status='ok'").fetchone()[0], 2)
        self.assertEqual(list(self.c.execute(production)), before)
        self.assertEqual(self.c.execute("SELECT count(*) FROM current_classification").fetchone()[0], 2)
        self.assertIsNone(self.c.execute("SELECT 1 FROM current_extraction").fetchone())

    def test_different_checkpoints_are_isolated(self):
        self.servers.return_value = (models.Endpoint("http://localhost/v1", "v1", "glimmer"),)
        desc.describe(self.c, ["2"])
        self.servers.return_value = (models.Endpoint("http://localhost/v1", "v2", "glimmer"),)
        self.chat.return_value = completion(json.dumps(EMPTY))
        self.assertEqual(desc.describe(self.c, ["2"])["descriptions"][2], EMPTY)
        self.assertEqual(self.c.execute("SELECT count(DISTINCT checkpoint) FROM photo_descriptions").fetchone()[0], 2)

    def test_unknown_or_invalid_selection_fails_before_any_image_read(self):
        for values in ([], ["all", "1"], ["3", "1"], ["-1"], ["0"], ["9223372036854775808"]):
            with self.assertRaises(ValueError):
                desc.describe(self.c, values)
        self.image.assert_not_called()

    def test_failure_is_sanitized_and_resume_only_reads_missing_images(self):
        self.chat.side_effect = [completion(json.dumps(MENU)), completion('{"omit_secret":123}')]
        with redirect_stdout(StringIO()) as log, self.assertRaisesRegex(ValueError, "incomplete"):
            desc.describe(self.c, ["all"], workers=1)
        self.assertNotIn("omit_secret", log.getvalue())
        row = self.c.execute("SELECT status,error FROM runs WHERE stage='describe'").fetchone()
        self.assertEqual(row[0], "failed")
        self.assertNotIn("omit_secret", row[1])
        self.chat.side_effect = None
        self.assertEqual(desc.describe(self.c, ["all"])["cached"], 1)
        self.assertEqual(self.chat.call_count, 3)

    def test_truncated_extra_and_inconsistent_answers_cannot_become_evidence(self):
        self.chat.return_value = completion(json.dumps(MENU), reason="length")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            desc.describe_one(None, target=SERVER)
        for bad in (dict(MENU, text_present=False), dict(MENU, subjects=["food", "food"]),
                    dict(MENU, guessed_venue="Example"), dict(MENU, caption="A\nB"),
                    dict(MENU, dishes_visible=["Noodles"]), dict(TRAIN, transport=None),
                    dict(TRAIN, service_number="not a number"), dict(MENU, text_present=1)):
            with self.assertRaises(ValueError):
                desc.Description.model_validate(bad)
