"""Independent binary cue judgments over synthetic photographs."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from crumbs import cues, descriptions, labels, score
from test_checkins import fixture
from test_descriptions import TRAIN


def payload(form, verdict):
    row = form["item"]
    return {"cue": form["cue"], "mode": form["mode"], "revision": row["revision"],
            "ticket": row["ticket"], "verdict": verdict}


def submit(c, form, verdict):
    return cues.save(c, form["item"]["media_id"], **payload(form, verdict))


DISH = "evidence_types.dish"


class CueTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def test_independent_labels_do_not_advance_category_revision_or_change_observations(self):
        c = self.c
        previous = labels.save(c, 1, {"category": "food", "revision": 0}, method="viewer")
        initial = dict(c.execute("SELECT media_id,labels_json FROM current_classification"))
        start = cues.form(c, DISH, "sample")
        self.assertEqual((start["available"], start["reviewed"], start["item"]["media_id"]), (3, 0, 1))
        self.assertEqual(set(start["item"]), {"media_id", "revision", "ticket", "verdict"})
        self.assertIsNone(start["item"]["verdict"])
        submit(c, start, "no")
        self.assertEqual(labels.read(c, 1), previous)
        self.assertEqual(cues.form(c, DISH, "sample")["item"]["media_id"], 2)
        self.assertEqual(cues.form(c, DISH, "sample", 2)["item"]["media_id"], 3)
        self.assertIsNone(cues.form(c, DISH, "sample", 3)["item"])
        self.assertEqual(cues.form(c, "privacy_cues.faces", "sample")["item"]["media_id"], 1)
        review = cues.form(c, DISH, "review")
        self.assertEqual(review["item"]["verdict"], "no")
        submit(c, review, "yes")
        self.assertEqual(cues.form(c, DISH, "review")["item"]["verdict"], "yes")
        self.assertEqual(c.execute("SELECT count(*) FROM labels WHERE field GLOB 'cue:*'").fetchone()[0], 2)
        self.assertEqual(score.latest_labels(c), {1: {"category": ["food"]}})
        self.assertEqual(dict(c.execute("SELECT media_id,labels_json FROM current_classification")), initial)
        self.assertEqual(set(cues.report(c)[DISH]), {"review"})

    def test_ticket_binds_photo_cue_mode_and_latest_answer(self):
        form = cues.form(self.c, DISH, "sample")
        options = payload(form, "yes")
        other = fixture()
        self.addCleanup(other.close)
        for conn, mid, edits in ((other, 1, {}), (self.c, 2, {}), (self.c, 1, {"cue": "subjects.food"}),
                                 (self.c, 1, {"mode": "stratified"}), (self.c, 1, {"revision": 1})):
            with self.assertRaises(labels.StaleLabel):
                cues.save(conn, mid, **(options | edits))
        self.assertEqual(cues.report(self.c), {})
        submit(self.c, form, "unsure")
        with self.assertRaises(labels.StaleLabel):
            submit(self.c, form, "yes")
        with self.assertRaises(ValueError):
            cues.form(self.c, "missing", "sample")
        with self.assertRaises(LookupError):
            cues.form(self.c, DISH, "review", 3)
        next_item = cues.form(self.c, DISH, "sample")
        with self.c:
            self.c.execute("UPDATE media_items SET content_hash='changed' WHERE id=2")
        with self.assertRaises(labels.StaleLabel):
            submit(self.c, next_item, "yes")

    def test_stratification_blocks_mix_predictions_and_exclude_unread_photos(self):
        c = self.c
        with c:
            c.execute("DELETE FROM classifications")
            for i in range(10, 31):
                c.execute("""INSERT INTO media_items(id,content_hash,source_path,rel_path,import_id)
                             VALUES (?,?,'synthetic','example.jpg',1)""", (i, f"new{i}"))
                data = {"evidence_types": ["dish"] if i < 24 else []}
                c.execute("""INSERT INTO classifications(media_id,model,checkpoint,labels_json)
                             VALUES (?,'muse-glimmer-30b','synthetic',?)""", (i, json.dumps(data)))
        self.assertEqual(cues.form(c, DISH, "sample")["available"], 24)
        after = None
        seen = []
        for i in range(21):
            f = cues.form(c, DISH, "stratified", after)
            self.assertEqual((f["available"], f["reviewed"]), (21, i))
            after = f["item"]["media_id"]
            seen.append(after)
            submit(c, f, "yes")
        self.assertEqual(seen[:10], [10, 11, 12, 13, 14, 24, 25, 26, 27, 28])
        self.assertEqual(set(seen), set(range(10, 31)))
        self.assertIsNone(cues.form(c, DISH, "stratified")["item"])
        stats = cues.report(c)[DISH]["stratified"]
        self.assertEqual((stats["tp"], stats["fn"]), (14, 7))

    def test_unsure_excluded_and_probabilities_scored_only_where_available(self):
        c = self.c
        with c:
            for i, p in enumerate((0.8, 0.6, 0.1), 1):
                data = {"evidence_types": ["dish"] if p > 0.5 else [], "evidence_probs": {"dish": p}}
                c.execute("UPDATE classifications SET labels_json=? WHERE media_id=?", (json.dumps(data), i))
        for v in ("yes", "no", "unsure"):
            submit(c, cues.form(c, DISH, "sample"), v)
        stats = cues.report(c)[DISH]["sample"]
        self.assertEqual((stats["tp"], stats["fp"], stats["unsure"], stats["judged"]), (1, 1, 1, 2))
        self.assertEqual(stats["probability"]["brier"], 0.2)
        self.assertEqual(stats["precision"], 0.5)
        self.assertEqual(labels.form(c, None)["labeled"], 0)

    def test_description_null_absent_missing_and_changed_checkpoint(self):
        c = self.c
        cue = "privacy_cues.faces"
        self.assertIsNone(cues.form(c, cue, "stratified")["item"])
        with c:
            run = c.execute("INSERT INTO runs(stage,created_by) VALUES ('describe','test')").lastrowid
            for mid, value in ((1, []), (2, None)):
                record = dict(TRAIN, privacy_cues=value)
                c.execute("""INSERT INTO photo_descriptions(media_id,model,checkpoint,created_by,data_json,run_id)
                          VALUES (?,?,?,?,?,?)""", (mid, *descriptions.active_key(), json.dumps(record), run))
        self.assertEqual(cues.form(c, cue, "stratified")["available"], 2)
        for v in ("no", "yes", "yes"):
            submit(c, cues.form(c, cue, "sample"), v)
        result = score.score_all(c)
        self.assertEqual((result["category_labels"], result["labeled_media"]), (0, 0))
        stats = result["cue_checks"][cue]["sample"]
        self.assertEqual((stats["tn"], stats["abstained"], stats["missing"]), (1, 1, 1))
        self.assertEqual(stats["coverage"], 0.333)
        with patch.object(descriptions, "active_key", return_value=("changed", "", "")):
            self.assertEqual(cues.report(c)[cue]["sample"]["missing"], 3)
        for key, expected in (("text_present", True), ("service_number", True), ("dishes_visible", None),
                              ("transport.train", True), ("subjects.food", False), ("meal_cue.dinner", None)):
            self.assertIn(key, cues.OPTIONS)
            self.assertIs(cues._value(TRAIN, key), expected)

    def test_compare_saved_classifiers_with_cue_only_answers(self):
        c = self.c
        with c:
            for mid in (1, 2, 3):
                data = {"category": "trip", "evidence_types": ["dish", "people"] if mid == 1 else [],
                        "evidence_probs": {"dish": 0.9 if mid == 1 else 0.1}}
                c.execute("UPDATE classifications SET labels_json=? WHERE media_id=?", (json.dumps(data), mid))
            empty = {"category": "food", "evidence_types": []}
            c.execute("""INSERT INTO classifications(media_id,model,checkpoint,role,labels_json)
                         VALUES (1,'placeholder','v1','comparator',?)""", (json.dumps(empty),))
        for v in ["yes", "no", "unsure"]:
            submit(c, cues.form(c, DISH, "sample"), v)
        submit(c, cues.form(c, "evidence_types.people", "sample"), "yes")
        with tempfile.TemporaryDirectory() as root:
            saved = Path(root) / "predictions.jsonl"
            saved.write_text(json.dumps({"file": "hash1.jpg", "category": "food", "evidence": []}))
            report = score.compare_models(c, [f"legacy={saved}"])
            self.assertEqual((report["labeled"], report["runs"]), (0, []))
            dish = report["cue_checks"][DISH]["sample"]
            self.assertEqual((dish["answers"], dish["common_answers"]), (3, 1))
            current, legacy = dish["runs"]
            self.assertEqual(current["common"]["tp"], 1)
            self.assertEqual(current["all"]["probability"]["brier"], 0.01)
            self.assertEqual((legacy["common"]["fn"], legacy["all"]["missing"]), (1, 1))
            self.assertEqual(legacy["all"]["unsure"], 1)
            people = report["cue_checks"]["evidence_types.people"]["sample"]["runs"]
            self.assertEqual(len(people), 1)
            self.assertEqual(people[0]["common"]["tp"], 1)
            self.assertNotIn("hash1", json.dumps(report))
            labels.save(c, 2, {"category": "trip", "revision": 0})
            report = score.compare_models(c, [f"legacy={saved}"])
            self.assertEqual(len(report["runs"]), 1)
            self.assertEqual((report["common"], report["common_evidence_photos"]), (1, 1))
            self.assertEqual(report["cue_checks"][DISH]["sample"], dish)

    def test_numeric_file_proves_support_for_later_questions(self):
        c = self.c
        key = "evidence_types.nature"
        submit(c, cues.form(c, key, "sample"), "no")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "numeric.jsonl"
            row = {"file": "hash1.jpg", "category": "other", "evidence_types": [],
                   "evidence_probs": dict.fromkeys(labels.EVIDENCE, .25)}
            path.write_text(json.dumps(row))
            run, = score.compare_models(c, [f"new={path}"])["cue_checks"][key]["sample"]["runs"]
            self.assertEqual(run["common"]["probability"]["brier"], .0625)
            for malformed in [True, 2, -1, float("nan"), "unknown"]:
                row["evidence_probs"]["nature"] = malformed
                path.write_text(json.dumps(row))
                with self.assertRaisesRegex(ValueError, "^Invalid comparison row on line 1$"):
                    score.compare_models(c, [f"new={path}"])
            row["evidence_probs"].pop("nature")
            path.write_text(json.dumps(row))
            with self.assertRaises(ValueError):
                score.compare_models(c, [f"new={path}"])

    def test_compare_description_versions_without_disclosing_text(self):
        c = self.c
        with c:
            run = c.execute("INSERT INTO runs(stage,created_by) VALUES ('describe','test')").lastrowid
            for version, mid, mode in [("v1", 1, None), ("v1", 2, []), ("v2", 1, ["train"])]:
                record = dict(TRAIN, transport=mode)
                c.execute("""INSERT INTO photo_descriptions(media_id,model,checkpoint,created_by,data_json,run_id)
                             VALUES (?,'vision','test',?,?,?)""", (mid, version, json.dumps(record), run))
        for v in ["yes", "no"]:
            submit(c, cues.form(c, "transport.train", "sample"), v)
        result = score.compare_models(c)["cue_checks"]["transport.train"]["sample"]
        self.assertEqual((result["answers"], result["common_answers"]), (2, 1))
        old, new = result["runs"]
        self.assertEqual((old["created_by"], old["common"]["abstained"], old["all"]["tn"]), ("v1", 1, 1))
        self.assertEqual((new["created_by"], new["common"]["tp"], new["all"]["missing"]), ("v2", 1, 1))
        self.assertNotIn(TRAIN["service_number"], json.dumps(result))
