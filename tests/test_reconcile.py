"""Ranked review queue and weight calibration (AUDIT BUG-14, BUG-15). Synthetic data only."""
import json
import sqlite3
import unittest
import unittest.mock

from crumbs import calibrate, db, reconcile
from crumbs.review import answer_question, open_questions


def _store():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    c.execute("INSERT INTO source_imports (id,kind,scope,source_ref) VALUES (1,'photos','s','s')")
    return c


def _visit(c, vid, photos, food=True, lat=35.0, text=None):
    c.execute("INSERT INTO visits (id,started_at,ended_at,started_utc,ended_utc,center_lat,center_lon,photo_count,created_by) "
              "VALUES (?,?,?,?,?,?,135.0,?,'group-synthetic')",
              (vid, f"2025-01-{vid:02d} 12:00:00", f"2025-01-{vid:02d} 13:00:00",
               f"2025-01-{vid:02d} 03:00:00", f"2025-01-{vid:02d} 04:00:00", lat, photos))
    for k in range(photos):
        mid = vid * 100 + k
        c.execute("INSERT INTO media_items (id,content_hash,source_path,rel_path,import_id,gps_lat,gps_lon) "
                  "VALUES (?,?,'s','s.jpg',1,?,135.0)", (mid, f"h{mid}", lat))
        c.execute("INSERT INTO visit_media VALUES (?,?)", (vid, mid))
        c.execute("INSERT INTO classifications (media_id,model,checkpoint,labels_json) VALUES (?,'muse-glimmer-30b','x',?)",
                  (mid, json.dumps({"category": "food" if food else "trip"})))
    if text:
        c.execute("INSERT INTO extractions (media_id,model,checkpoint,data_json) VALUES (?,'muse-glimmer-30b','x',?)",
                  (vid * 100, json.dumps({"place_name_candidates": [{"name": text, "basis": "signage"}]})))


def _place(c, pid, name, lat=35.0):
    c.execute("INSERT INTO places (id,external_id,name,lat,lon,source) VALUES (?,?,?,?,135.0,'synthetic')",
              (pid, f"synthetic:{pid}", name, lat))


def _cand(c, vid, pid, d, evidence="gps"):
    c.execute("INSERT INTO visit_place_candidates (visit_id,place_id,distance_m,evidence,score,created_by) "
              "VALUES (?,?,?,?,0,?)", (vid, pid, d, evidence, f"synthetic-{evidence}"))


class QueueTests(unittest.TestCase):
    def build(self):
        c = _store()
        _place(c, 1, "Synthetic Grill")
        _place(c, 2, "Synthetic Noodles")
        _visit(c, 1, photos=8)                # close call between two places: most uncertain
        _cand(c, 1, 1, 40)
        _cand(c, 1, 2, 45)
        _visit(c, 2, photos=1)                # one far candidate, one photo
        _cand(c, 2, 2, 280)
        _visit(c, 3, photos=3)                # sign-confirmed: strong, no question
        _cand(c, 3, 1, 30)
        _cand(c, 3, 1, 30, "signage-text")
        _visit(c, 4, photos=2, food=False, text="SYNTH TEA HOUSE")  # sign read, no place matched
        _visit(c, 5, photos=2)                # food, nothing nearby
        c.commit()
        return c

    def test_kinds_ranking_and_budget(self):
        c = self.build()
        out = reconcile.reconcile_all(c, budget=3)
        self.assertEqual(out["eligible_by_kind"], {"place": 2, "sign": 1, "unknown-food": 1})
        self.assertEqual(out["questions_open"], 3)
        self.assertEqual(out["candidate-strong"], 1)
        q = c.execute("SELECT visit_id, kind FROM review_questions WHERE status='open' ORDER BY priority DESC").fetchall()
        self.assertEqual(q[0]["visit_id"], 1)  # the close call with the most photos leads
        self.assertNotIn(3, [r["visit_id"] for r in q])
        self.assertEqual([x["question_id"] for x in open_questions(c, 10)][:1],
                         [c.execute("SELECT id FROM review_questions WHERE visit_id=1").fetchone()[0]])

    def test_bounded_review_batch_reads_only_its_photos_once(self):
        c = self.build()
        reconcile.reconcile_all(c, budget=10)
        queries = []
        c.set_trace_callback(queries.append)
        self.assertEqual(open_questions(c, -1), [])
        cards = open_questions(c, 10)
        reads = [q for q in queries if "FROM current_extraction" in q]
        self.assertEqual(len(reads), 1)
        self.assertIn("WHERE visit_id IN", reads[0])
        self.assertEqual(sum("current_media_time" in q for q in queries), len(cards))
        sign = next(q for q in cards if q["kind"] == "sign")
        self.assertEqual(sign["visit"]["media"][0], 400)

    def test_sign_question_confirm_names_the_place_and_is_not_asked_again(self):
        c = self.build()
        reconcile.reconcile_all(c, budget=10)
        qid = c.execute("SELECT id FROM review_questions WHERE kind='sign'").fetchone()[0]
        with unittest.mock.patch("crumbs.review.visit_card", return_value={}):
            answer_question(c, qid, "confirm")
        user = c.execute("SELECT status, reasons_json FROM visit_resolutions WHERE visit_id=4 AND created_by='user'").fetchone()
        self.assertEqual(user["status"], "named")
        self.assertEqual(json.loads(user["reasons_json"])["name"], "SYNTH TEA HOUSE")
        reconcile.reconcile_all(c, budget=10)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM review_questions WHERE visit_id=4 AND status='open'").fetchone()[0], 0)


class CalibrateTests(unittest.TestCase):
    def test_only_candidate_judgments_are_labels(self):
        for action, name, labels in (
            ("confirm", None, [1]), ("reject", None, [0]), ("skip", None, []),
            ("name", "Synthetic Grill", []), ("name", "A different place", []),
        ):
            with self.subTest(action=action, name=name):
                c = QueueTests().build()
                reconcile.reconcile_all(c)
                qid = c.execute("SELECT id FROM review_questions WHERE visit_id = 1").fetchone()[0]
                answer_question(c, qid, action, name)
                # Another signal for this candidate must not count it twice.
                _cand(c, 1, 1, 40, "signage-text")
                self.assertEqual([label for _, label in calibrate.examples(c)], labels)
                progress = calibrate.progress(c)
                self.assertEqual(progress["answers"], len(labels))
                self.assertEqual(progress["positives"], sum(labels))
                self.assertEqual(progress["negatives"], len(labels) - sum(labels))
                report = calibrate.fit(c)
                self.assertEqual(progress, {k: report[k] for k in progress})
                c.execute("DELETE FROM visit_place_candidates WHERE visit_id=1 AND place_id=1")
                with unittest.mock.patch("crumbs.locations._track", side_effect=AssertionError):
                    self.assertEqual(calibrate.progress(c)["answers"], 0)
                    self.assertEqual(calibrate.fit(c)["answers"], 0)
                c.close()

    def test_single_class_still_needs_evidence_after_minimum(self):
        for label in (0, 1):
            report = calibrate.fit(None, [({}, label)] * (calibrate.MIN_ANSWERS + 1))
            self.assertFalse(report["ready"])
            self.assertEqual(report["needed"], 1)
            self.assertEqual(report["status"], "insufficient")

    def test_too_few_answers_changes_nothing(self):
        c = _store()
        self.assertEqual(calibrate.fit(c)["status"], "insufficient")
        self.assertEqual(reconcile.active_weights(c)[1], "hand")

    def test_fit_learns_that_signs_matter_more_than_proximity(self):
        base = {"signage": 0, "gps": 0.0, "stay_overlap": 0, "stay_near": 0, "track": 1, "food": 1}
        exs = []
        for i in range(40):  # sign matches: right 9 times in 10; GPS-only: right 1 time in 4
            exs.append(({**base, "signage": 1, "gps": 0.8}, 0 if i % 10 == 0 else 1))
            exs.append(({**base, "gps": 0.9}, 1 if i % 4 == 0 else 0))
        report = calibrate.fit(_store(), exs)
        self.assertEqual(report["status"], "fitted")
        self.assertTrue(report["ready"])
        self.assertEqual(report["needed"], 0)
        w = report["weights"]
        self.assertGreater(w["signage"], w["gps"])
        self.assertLess(w["gps"] * 0.9 + w["track"] + w["food"], w["weak_min"])  # GPS-only stays below "likely"
        c = _store()
        set_id = calibrate.apply(c, report)
        self.assertEqual(reconcile.active_weights(c)[1], f"set{set_id}")
        calibrate.reset(c)
        self.assertEqual(reconcile.active_weights(c)[1], "hand")


if __name__ == "__main__":
    unittest.main()
