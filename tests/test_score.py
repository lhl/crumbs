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

    def test_method_counts_describe_only_the_latest_decision_on_each_slice(self):
        with self.c:
            self.c.execute("UPDATE labels SET method='sample' WHERE media_id=2")
            self.c.execute("UPDATE classifications SET created_by='classify-v2-local' WHERE model='synthetic'")
            self.c.execute("""UPDATE classifications SET created_by='classify-v3-local'
                              WHERE model='synthetic' AND json_extract(labels_json,'$.category')='food'""")
            self.c.execute("""INSERT INTO classifications(media_id,model,checkpoint,labels_json)
                              VALUES(2,'synthetic','v2','{"category":"unknown"}')""")
            self.c.execute("""INSERT INTO classifications(media_id,model,checkpoint,role,created_by,labels_json)
                              VALUES(1,'synthetic','v2','comparator','classify-v3-dry-long','{"category":"trip"}')""")
        result = {r["role"]: r["decision_methods"] for r in score.compare_models(self.c)["runs"]
                  if r["model"] == "synthetic"}
        self.assertEqual(result["production"], {
            "all": {"classify-v3-local": 1, "unrecorded": 1}, "common": {"classify-v3-local": 1},
            "sample": {"unrecorded": 1}})
        self.assertEqual(result["comparator"], {
            "all": {"classify-v3-dry-long": 1}, "common": {"classify-v3-dry-long": 1}, "sample": {}})

    def test_file_is_read_only_and_output_is_aggregate(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "synthetic.jsonl"
            path = "ignored-source/hash1.jpg"
            row = {"file": path, "category": "food", "raw": "synthetic scratch"}
            p.write_text(json.dumps(row) + '\n{"file":"hash2.jpg","pred":"unknown"}\n')
            initial = self.c.total_changes
            out = score.compare_models(self.c, [f"test={p}"])
            self.assertNotIn("decision_methods", next(r for r in out["runs"] if r["role"] == "file"))
            self.assertEqual(self.c.total_changes, initial)
            self.assertNotIn("hash1", json.dumps(out))
            self.assertNotIn("scratch", json.dumps(out))
            self.assertEqual(out["runs"][-1]["all"]["food"]["f1"], 0.667)
            for text in ("{}", '{"file":"unrelated.jpg","category":"food"}',
                         json.dumps(row) + "\n" + json.dumps({**row, "category": "trip"})):
                p.write_text(text)
                with self.assertRaises(ValueError):
                    score.compare_models(self.c, [f"test={p}"])

    def test_probability_comparison_has_its_own_shared_subset(self):
        def row(mid, food):
            return {"file": f"hash{mid}.jpg", "category": "food" if food > .5 else "unknown",
                    "category_probs": {"food": food, "unknown": 1 - food}}

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "synthetic.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in [row(1, .2), row(2, 1), row(3, 0)]))
            self.c.execute("UPDATE labels SET method='sample' WHERE media_id=1")
            self.c.execute("UPDATE classifications SET labels_json=? WHERE media_id=1 AND model='synthetic'",
                           (json.dumps(row(1, .25)),))
            out = score.compare_models(self.c, [f"saved={p}"])
            self.assertNotIn("food_probability", out["runs"][0])
            saved, db = (r["food_probability"] for r in reversed(out["runs"][-2:]))
            self.assertEqual(db["common"]["scored"], 1)
            self.assertEqual(db["all"]["missing"], 2)
            self.assertEqual(db["common"]["brier"], .5625)
            self.assertEqual(saved["common"]["brier"], .64)
            self.assertEqual(saved["sample"]["brier"], .64)
            self.assertEqual(saved["all"]["brier"], .21333)
            self.assertEqual([b["range"] for b in saved["all"]["bins"]], [[0, .2], [.2, .4], [.8, 1]])
            self.assertEqual(saved["all"]["bins"][1]["food_rate"], 1)
            self.c.execute("INSERT INTO classifications(media_id,model,checkpoint,labels_json) "
                           """VALUES (1,'synthetic','v2','{"category":"food"}')""")
            changed = score.compare_models(self.c, [f"saved={p}"])
            self.assertNotIn("food_probability", changed["runs"][1])
            self.assertEqual(changed["runs"][-1]["food_probability"]["common"]["scored"], 3)

    def test_invalid_or_conflicting_distributions_fail_with_only_a_line_number(self):
        row = {"file": "private/hash1.jpg", "category": "food"}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "synthetic.jsonl"
            for bad in (None, 1, {"food": True, "unknown": 0}, {"food": 0, "unknown": .2},
                        {"food": 1.1, "unknown": -.1}, {"trip": 1, "unknown": 0},
                        {"food": float("nan"), "unknown": 0}, {"food": 0, "private": 1}):
                path.write_text(json.dumps({**row, "category_probs": bad}))
                with self.assertRaisesRegex(ValueError, "^Invalid comparison row on line 1$"):
                    score.compare_models(self.c, [f"saved={path}"])
            path.write_text("\n".join(json.dumps({**row, "category_probs": {"food": p, "other": 1-p}})
                                      for p in (.7, .8)))
            with self.assertRaisesRegex(ValueError, "line 2"):
                score.compare_models(self.c, [f"saved={path}"])

    def test_evidence_comparison_uses_only_shared_decisions_and_supported_options(self):
        self.c.execute("UPDATE classifications SET labels_json=? WHERE model='synthetic'",
                       (json.dumps({"category": "food", "evidence_types": []}),))
        self.c.execute("UPDATE classifications SET labels_json=? WHERE model!='synthetic'",
                       (json.dumps({"category": "food", "evidence_types": ["menu"]}),))
        self.c.executemany("INSERT INTO labels(media_id,field,value) VALUES (?,'evidence',?)",
                           [(1, "menu"), (2, "people"), (2, "sign"), (3, "dish")])
        self.c.execute("UPDATE labels SET method='sample' WHERE media_id=1")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "input.jsonl"
            rows = [{"file": "hash1.jpg", "category": "food", "evidence": [{"label": "menu", "confidence": .9}]},
                    {"file": "hash2.jpg", "parsed": {"category": "trip", "evidence_types": ["sign"]}},
                    {"file": "hash3.jpg", "category": "food", "evidence_sims": {"dish": .97}}]
            path.write_text("\n".join(map(json.dumps, rows)))
            report = score.compare_models(self.c, [f"decision={path}"])
            self.assertEqual(report["common_evidence_photos"], 2)
            current, placeholder, saved = report["runs"]
            self.assertNotIn("common_evidence", placeholder)
            self.assertEqual(current["common_evidence"]["recall"], .5)
            self.assertEqual(saved["common_evidence"]["recall"], 1)
            self.assertEqual(saved["common_evidence"]["positives"], 2)
            self.assertEqual(saved["sample_evidence"]["positives"], 1)
            self.assertIsNone(saved["common_evidence"]["precision"])
            self.assertNotIn("probability", saved["common_evidence"]["per_label"]["menu"])
            self.assertNotIn("people", saved["common_evidence"]["per_label"])
            for extra in ([], {"dish": "yes"}, [{"label": "private"}]):
                path.write_text(json.dumps(rows[0]) + "\n" + json.dumps({**rows[0], "evidence": extra}))
                with self.assertRaisesRegex(ValueError, "^Invalid comparison row on line 2$"):
                    score.compare_models(self.c, [f"decision={path}"])

    def test_routing_uses_active_reads_and_does_not_treat_missing_as_negative(self):
        from crumbs import extract

        c = self.c
        with c:
            c.execute("DELETE FROM extractions")
            c.execute("DELETE FROM classifications WHERE media_id=3")
            c.execute("UPDATE classifications SET labels_json=? WHERE model!='synthetic'",
                      (json.dumps({"category": "other", "evidence_types": []}),))
            c.execute("UPDATE classifications SET labels_json=? WHERE media_id=1 AND model!='synthetic'",
                      (json.dumps({"category": "other", "evidence_types": ["document"]}),))
            c.execute("UPDATE labels SET method='sample' WHERE media_id=2")
            c.executemany("INSERT INTO classifications(media_id,model,checkpoint,role,labels_json) "
                          "VALUES (?,'test','v1','comparator',?)",
                          [(m, json.dumps({"category": "trip", "evidence_types": items}))
                           for m, items in [(1, []), (2, ["sign"]), (3, ["menu"])]])
        before = [r["id"] for r in extract.extraction_targets(c)]
        self.assertEqual(before, [1])
        changes = c.total_changes
        run = next(r for r in score.compare_models(c)["runs"] if r["model"] == "test")
        self.assertFalse(c.in_transaction)
        self.assertEqual(c.total_changes, changes)
        self.assertEqual([r["id"] for r in extract.extraction_targets(c)], before)
        self.assertEqual(run["routing"], {
            "photos": 2, "marked": 2, "active": {"photos": 1, "marked": 1}, "candidate": {"photos": 1, "marked": 1},
            "added": {"photos": 1, "marked": 1}, "lost": {"photos": 1, "marked": 1}, "union": {"photos": 2, "marked": 2}})
        self.assertEqual(run["sample_routing"]["added"], {"photos": 1, "marked": 1})
        with c:
            c.execute("DELETE FROM classifications WHERE model='muse-glimmer-30b'")
        run = next(r for r in score.compare_models(c)["runs"] if r["model"] == "test")
        self.assertEqual(run["routing"]["photos"], 0)
        self.assertEqual(run["incremental_reads"]["unread"], {"photos": 0, "targets": 0})

    def test_incremental_reads_reuse_only_active_extractions_and_include_document_targets(self):
        from crumbs import extract

        c = self.c
        with c:
            c.execute("INSERT INTO labels(media_id,field,value) VALUES (3,'evidence','document')")
            c.execute("UPDATE labels SET method='sample' WHERE media_id IN (1,3)")
            c.execute("""UPDATE classifications SET labels_json=CASE WHEN media_id=3
                         THEN '{"category":"trip","evidence_types":[]}'
                         ELSE '{"category":"food","evidence_types":["dish"]}' END
                         WHERE model!='synthetic'""")
            c.execute("UPDATE extractions SET checkpoint='earlier' WHERE media_id=1")
            c.execute("UPDATE extractions SET role='comparator' WHERE media_id=2")
            c.execute("UPDATE extractions SET model='different' WHERE media_id=3")
            c.executemany("INSERT INTO classifications(media_id,model,checkpoint,role,labels_json) "
                          "VALUES (?,'candidate','v1','comparator',?)",
                          [(m, json.dumps({"category": "trip", "evidence_types": ["document"] if m == 3 else []}))
                           for m in (1, 2, 3)])
        changes = c.total_changes
        result = next(r for r in score.compare_models(c)["runs"] if r["model"] == "candidate")
        self.assertEqual(c.total_changes, changes)
        self.assertEqual(result["routing"]["marked"], 2)
        self.assertEqual(result["routing"]["lost"]["photos"], 2)
        self.assertEqual(result["routing"]["candidate"], {"photos": 1, "marked": 0})
        self.assertEqual([row["id"] for row in extract.extraction_targets(c, active=True)], [2])
        one, two = {"photos": 1, "targets": 1}, {"photos": 2, "targets": 2}
        self.assertEqual(result["incremental_reads"], {
            "cached": one, "unread": two, "active": one, "candidate": one, "added": one, "lost": one, "union": two})
        self.assertEqual(result["sample_incremental_reads"]["lost"], {"photos": 0, "targets": 0})
        self.assertEqual(result["sample_incremental_reads"]["added"], one)
