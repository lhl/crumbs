"""Offline comparison with abstentions, missing reads and stored comparator files."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from crumbs import score
from test_checkins import fixture


class ScoreTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.c.executemany("INSERT INTO labels(media_id,field,value) VALUES (?, 'category', ?)",
                           [(1, 'personal'), (2, 'food'), (3, 'trip'), (1, 'food')])
        self.c.execute("UPDATE classifications SET labels_json=? WHERE media_id=3", ('{"category":"unknown"}',))
        self.c.execute("INSERT INTO classifications(media_id,model,checkpoint,labels_json) "
                       """VALUES (1,'synthetic','v2','{"category":"unknown"}'),
                                 (1,'synthetic','v2','{"category":"food"}')""")
        self.c.commit()

    def test_common_slice_uses_latest_and_keeps_abstentions(self):
        self.c.execute("DELETE FROM classifications WHERE media_id=2")
        out = score.compare_models(self.c)
        self.assertEqual((out["labeled"], out["common"], out["common_food"]), (3, 1, 1))
        model = out["runs"][1]
        self.assertEqual(model["all"]["missing"], 2)
        self.assertEqual(model["all"]["food"]["recall"], 0.5)
        self.assertEqual(model["common"]["food"]["f1"], 1)
        report = score.score_all(self.c)["category"]
        self.assertEqual(report["accuracy_when_decided"], 1)
        self.assertEqual((report["abstentions_on_labeled"], report["missing"]), (1, 1))
        self.assertEqual(report["confusion"]["food->missing"], 1)
        self.c.execute("DELETE FROM labels")
        self.assertEqual(score.compare_models(self.c)["runs"], [])

    def test_file_is_read_only_and_output_is_aggregate(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "synthetic.jsonl"
            path = "ignored-source/hash1.jpg"
            row = {"file": path, "category": "food", "raw": "synthetic scratch"}
            p.write_text(json.dumps(row) + '\n{"file":"hash2.jpg","pred":"unknown"}\n')
            initial = self.c.total_changes
            out = score.compare_models(self.c, [f"test={p}"])
            self.assertEqual(self.c.total_changes, initial)
            self.assertNotIn("hash1", json.dumps(out))
            self.assertNotIn("scratch", json.dumps(out))
            self.assertEqual(out["runs"][-1]["all"]["food"]["f1"], 0.667)
            for text in ("{}", '{"file":"unrelated.jpg","category":"food"}',
                         json.dumps(row) + "\n" + json.dumps({**row, "category": "trip"})):
                p.write_text(text)
                with self.assertRaises(ValueError):
                    score.compare_models(self.c, [f"test={p}"])
