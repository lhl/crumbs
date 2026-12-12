"""Compare fixed visual queries without an optional model or real images."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from crumbs import cli, config, db, image_eval, score
from test_checkins import fixture


class ImageEvaluation(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(tuple(image_eval.PROMPTS), score.SHARED_EVIDENCE)

    def test_empty_or_missing_checkpoint(self):
        with patch.object(image_eval, "_encode") as encode, self.assertRaisesRegex(ValueError, "category labels"):
            image_eval.evaluate(self.c, self.directory)
        encode.assert_not_called()
        self.c.execute("INSERT INTO labels(media_id,field,value) VALUES (1,'category','food')")
        with self.assertRaisesRegex(ValueError, "safetensors"):
            image_eval.evaluate(self.c, self.directory)
        self.assertTrue(self.c.in_transaction)

    def test_stable_order_and_count_extra_only_with_a_corresponding_read(self):
        media = list(range(31))
        marks = {m: {"evidence": []} for m in media}
        for m in (0, 4, 5, 23, 24):
            marks[m]["evidence"].append("dish")
        marks[30]["evidence"] = ["menu", "document"]
        saved = {("run", None, "file"): {
            0: {"evidence_types": ["dish"]}, 4: {"evidence_types": []},
            24: {"evidence_types": ["dish"]}, 30: {"evidence_types": ["sign"]}}}
        matrix = np.zeros((31, 8))
        matrix[30, 1] = 1
        report = image_eval._rank(media, marks, saved, matrix)
        self.assertEqual(report["fields"]["dish"], {"marked": 5, "top1": 1, "top5": 2, "top24": 4})
        self.assertEqual(report["fields"]["menu"]["top1"], 1)
        self.assertEqual((report["marks"], report["top24"]), (6, 5))
        comparison, = report["comparisons"]
        self.assertEqual(comparison.pop("extra_by_field"), dict(dict.fromkeys(image_eval.PROMPTS, 0), dish=1, menu=1))
        self.assertEqual(comparison, {"model": "run", "role": "file", "checkpoint": None,
                                      "photos": 4, "marked": 4, "tagged": 2, "top24": 3, "extra_top24": 2})
        matrix[30, 0] = np.inf
        for invalid in [matrix, matrix[:, :2], matrix[:3]]:
            with self.assertRaisesRegex(ValueError, "Invalid"):
                image_eval._rank(media, marks, saved, invalid)

    def test_cli_latest_pass_join_and_no_writes(self):
        self.c.executemany("INSERT INTO labels(media_id,field,value) VALUES (?,?,?)", [
            (2, "category", "food"), (2, "evidence", "dish"), (1, "category", "trip"),
            (1, "evidence", "menu"), (2, "category", "other"), (2, "evidence", "sign")])
        self.c.commit()
        filename = self.directory / "sample.jsonl"
        filename.write_text(json.dumps({"file": "hash1.jpg", "category": "trip", "evidence_types": ["menu"]}))
        archive = self.directory / "test.db"
        conn = db.connect(archive)
        self.addCleanup(conn.close)
        self.c.backup(conn)
        output = StringIO()
        before = list(conn.execute("SELECT * FROM revisions"))
        with patch.object(config, "DB_PATH", archive), redirect_stdout(output), patch.object(
            image_eval, "_encode", return_value=(np.zeros((2, 8)), "float32")
        ) as encode:
            self.assertEqual(cli.main(["evaluate-image-search", str(self.directory), f"test={filename}"]), 0)
        encode.assert_called_once_with(self.directory.resolve(), ["hash1", "hash2"])
        result = json.loads(output.getvalue())
        self.assertEqual((result["photos"], result["marks"], result["fields"]["dish"]["marked"]), (2, 2, 0))
        run, = [r for r in result["comparisons"] if r["role"] == "file"]
        self.assertEqual((run["tagged"], run["extra_top24"]), (1, 0))
        self.assertEqual(before, list(conn.execute("SELECT * FROM revisions")))
        self.assertNotIn("hash", output.getvalue())
        self.assertNotIn(str(filename), output.getvalue())
