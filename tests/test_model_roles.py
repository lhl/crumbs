"""Separate comparison runs from the active archive, including upgrades."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

from crumbs import classify, config, db, extract, migrations, pipeline, score
from test_ask_review import build_store


class ModelRoleTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "synthetic.db"
        self.c = db.connect(self.path)
        self.addCleanup(self.c.close)

    def test_cue_scope_excludes_category_only_uncertain_and_superseded_answers(self):
        c = self.c
        db.init_schema(c)
        build_store(c)
        with c:
            c.executemany("INSERT INTO labels(media_id,field,value,method) VALUES (?,?,?,'sample')", [
                (1, "category", "food"), (1, "cue:evidence_types.menu", "yes"),
                (2, "cue:evidence_types.dish", "yes"), (2, "cue:evidence_types.dish", "unsure"),
                (3, "cue:evidence_types.dish", "no"), (3, "cue:evidence_types.menu", "yes")])
        item = {"parsed": {"category": "food", "evidence_types": ["menu"]}, "raw": {}}
        with patch("crumbs.classify.classify_one", return_value=item) as predict:
            with self.assertRaises(ValueError):
                classify.classify_all(c, cue="dish")
            with self.assertRaises(ValueError):
                classify.classify_all(c, labeled_only=True, cue="privacy_cues.faces")
            with self.assertRaises(ValueError):
                classify.classify_all(c, labeled_only=True, pending=[1], cue="dish")
            before = c.total_changes
            preview = pipeline.status(c)["comparison_pending"]
            self.assertEqual(c.total_changes, before)
            self.assertEqual(preview["category"], 1)
            self.assertEqual(preview["cues"]["dish"], 1)
            self.assertEqual(preview["cues"]["menu"], 2)
            self.assertEqual(preview["cues"]["receipt"], 0)
            self.assertEqual(sum(preview["cues"].values()), 3)
            self.assertEqual(classify.classify_all(c, labeled_only=True, cue="receipt")["classified"], 0)
            predict.assert_not_called()
            self.assertEqual(classify.classify_all(c, labeled_only=True, cue="dish")["classified"], 1)
            self.assertEqual(predict.call_args.args[0].name, "hash3.jpg")
            self.assertEqual(pipeline.status(c)["comparison_pending"]["cues"]["menu"], 1)
            self.assertEqual(classify.classify_all(c, labeled_only=True, cue="dish")["classified"], 0)
            self.assertEqual(classify.classify_all(c, labeled_only=True, cue="menu")["classified"], 1)
            self.assertEqual(predict.call_args.args[0].name, "hash1.jpg")
            self.assertEqual(classify.classify_all(c, labeled_only=True)["classified"], 0)
            after = pipeline.status(c)["comparison_pending"]
            self.assertEqual(after["category"] + sum(after["cues"].values()), 0)
            self.assertEqual(predict.call_count, 2)
        self.assertEqual(c.execute("SELECT count(*) FROM current_classification").fetchone()[0], 3)
        run, = score.compare_models(c)["cue_checks"]["evidence_types.dish"]["sample"]["runs"]
        self.assertEqual((run["all"]["tn"], run["all"]["unsure"]), (1, 1))

    def test_old_comparators_are_tagged_only_when_known_or_replaced(self):
        c = self.c
        with patch.object(migrations, "MIGRATIONS", [m for m in migrations.MIGRATIONS if m[0] < 22]):
            db.init_schema(c)
        build_store(c)
        with c:
            for table, field in (("classifications", "labels_json"), ("extractions", "data_json")):
                c.execute(f"UPDATE {table} SET checkpoint='gguf-q4_k_m+mmproj'")
                c.executemany(f"INSERT INTO {table}(media_id,model,checkpoint,{field}) VALUES (?,?,?,'{{}}')",
                              [(1, config.LOCAL_MODEL, "fp8-block-vllm"), (2, "glimmer-de", "one"),
                               (3, "pe-core-l14-336", "two")])
        c.close()
        c = db.connect(self.path)
        self.addCleanup(c.close)
        self.assertEqual(c.execute("SELECT count(*) FROM current_classification").fetchone()[0], 3)
        db.init_schema(c)
        db.init_schema(c)
        for table, view in (("classifications", "current_classification"), ("extractions", "current_extraction")):
            self.assertEqual([r[0] for r in c.execute(f"SELECT role FROM {table} ORDER BY id")],
                             ["comparator", "production", "production", "production", "comparator", "comparator"])
            self.assertEqual(dict(c.execute(f"SELECT media_id,id FROM {view}")), {1: 4, 2: 2, 3: 3})
            self.assertEqual(c.execute(f"SELECT count(*) FROM {table} WHERE created_by IS NULL AND run_id IS NULL")
                             .fetchone()[0], 6)
        self.assertIsNone(c.execute("PRAGMA foreign_key_check").fetchone())

    def test_same_model_checkpoint_keeps_distinct_roles_and_does_not_stale_pipeline(self):
        c = self.c
        db.init_schema(c)
        build_store(c)
        with c:
            c.execute("UPDATE classifications SET checkpoint=?", (config.GLIMMER_CHECKPOINT,))
            for cat in ("personal", "food"):
                c.execute("INSERT INTO labels(media_id,field,value) VALUES (1,'category',?)", (cat,))
            c.execute("INSERT INTO labels(media_id,field,value) VALUES (2,'dish','soup')")
        pipeline.run(c, inference=False)
        item = {"parsed": {"category": "trip"}, "raw": {}}
        with patch("crumbs.classify.classify_one", return_value=item) as predict:
            self.assertEqual(classify.classify_all(c, labeled_only=True)["classified"], 1)
            self.assertEqual(classify.classify_all(c, labeled_only=True)["classified"], 0)
            self.assertEqual(predict.call_count, 1)
        with c:
            c.execute("INSERT INTO extractions(media_id,model,checkpoint,role,data_json) "
                      "VALUES (1,?,?,'comparator','{}')", (config.LOCAL_MODEL, config.GLIMMER_CHECKPOINT))
        self.assertEqual(len(extract.extraction_targets(c)), 3)
        self.assertEqual(c.execute("SELECT id FROM current_extraction WHERE media_id=1").fetchone()[0], 1)
        current = c.execute("SELECT labels_json FROM current_classification WHERE media_id=1").fetchone()[0]
        self.assertEqual(json.loads(current)["category"], "food")
        self.assertEqual({r["role"]: r["all"]["food"]["tp"] for r in score.compare_models(c)["runs"]},
                         {"production": 1, "comparator": 0})
        self.assertEqual(pipeline.run(c, inference=False), {})
        with c:
            c.execute("DELETE FROM classifications WHERE role='production' AND media_id=1")
        self.assertEqual(pipeline.status(c)["pending"]["classify"], 1)
        with patch("crumbs.classify.classify_one", return_value=item):
            self.assertEqual(classify.classify_all(c)["classified"], 1)
        self.assertIn("candidates", pipeline.status(c)["stale"])

    def test_interrupted_comparison_resumes_with_only_missing_labels(self):
        c = self.c
        db.init_schema(c)
        build_store(c)
        with c:
            c.executemany("INSERT INTO labels(media_id,field,value) VALUES (?,'category','food')",
                          [(1,), (2,), (3,)])
        item = {"parsed": {"category": "food"}, "raw": {}}
        with patch("crumbs.classify.classify_one", side_effect=[item, URLError("offline")]):
            first = classify.classify_all(c, workers=1, labeled_only=True)
        self.assertEqual((first["classified"], first["failed"], first["unattempted"]), (1, 1, 1))
        with patch("crumbs.classify.classify_one", return_value=item) as retry:
            self.assertEqual(classify.classify_all(c, workers=1, labeled_only=True)["classified"], 2)
            self.assertEqual(retry.call_count, 2)
        self.assertEqual(c.execute("SELECT count(*) FROM classifications WHERE role='comparator'").fetchone()[0], 3)
