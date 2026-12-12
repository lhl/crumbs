"""Stale clients, conflicting regroupings and migration on synthetic data."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import threading
from unittest import TestCase

from crumbs import ask, calibrate, corrections, db, migrations, reconcile, review
from test_ask_review import build_store
import test_reconcile

# Use the same competing places as the ranking tests.
def fixture():
    return test_reconcile.QueueTests().build()


class ReviewIdentityTests(TestCase):
    def test_reopen_is_durable_but_keeps_the_old_question_closed(self):
        c = fixture()
        self.addCleanup(c.close)
        reconcile.reconcile_all(c)
        original = review.inbox(c, kind="place")["question"]["question_id"]
        review.answer_question(c, original, "confirm")
        old = review.inbox(c)["history"][0]["reopen"]
        self.assertEqual(calibrate.progress(c)["positives"], 1)
        qid = review.reopen(c, **old)["question_id"]
        info = review.inbox(c)
        self.assertEqual([a["status"] for a in info["history"]], ["reopened", "confirmed"])
        self.assertFalse(any(a["reopen"] for a in info["history"]))
        self.assertEqual(info["question"]["question_id"], qid)
        self.assertGreater(qid, original)
        self.assertEqual(info["calibration"]["answers"], 0)
        self.assertNotEqual(ask.visit_place(c, 1)["status"], "confirmed")
        with self.assertRaises(ValueError):
            review.answer_question(c, original, "confirm")
        with self.assertRaises(ValueError):
            review.reopen(c, **old)
        with c:
            c.execute("DELETE FROM review_questions")
            c.execute("DELETE FROM visit_resolutions")
            corrections.reproject(c, reconcile.ALGO)
        self.assertIsNotNone(review.inbox(c)["question"])
        reconcile.reconcile_all(c, budget=0)
        next_q = review.inbox(c)["question"]
        self.assertEqual(next_q["kind"], "place")
        self.assertGreater(next_q["question_id"], qid)
        review.answer_question(c, next_q["question_id"], "reject")
        self.assertEqual(calibrate.progress(c)["negatives"], 1)
        self.assertEqual(review.inbox(c)["counts"], {"answered": 1})
        self.assertEqual(c.execute("SELECT count(*) FROM corrections").fetchone()[0], 3)

    def test_reopen_detects_rebuilt_or_changed_stops(self):
        c = fixture()
        self.addCleanup(c.close)
        reconcile.reconcile_all(c)
        q = review.inbox(c, kind="sign")["question"]
        review.answer_question(c, q["question_id"], "skip")
        old = review.inbox(c)["history"][0]["reopen"]
        self.assertTrue(old)
        with c:
            c.execute("DELETE FROM review_questions")
            c.execute("DELETE FROM visit_resolutions")
            corrections.reproject(c, reconcile.ALGO)
        with self.assertRaises(ValueError):
            review.reopen(c, **old)
        current = review.inbox(c)["history"][0]["reopen"]
        with c:
            c.execute("UPDATE visit_media SET visit_id=4 WHERE media_id=100")
        with self.assertRaises(ValueError):
            review.reopen(c, **current)
        self.assertIsNone(review.inbox(c)["history"][0]["reopen"])
        with c:
            c.execute("UPDATE visit_media SET visit_id=1 WHERE media_id=100")
        review.reopen(c, **current)
        self.assertEqual(review.inbox(c)["question"]["kind"], "sign")

    def test_confirming_an_alternative_survives_regrouping(self):
        c = fixture()
        self.addCleanup(c.close)
        reconcile.reconcile_all(c)
        q = review.inbox(c, kind="place")["question"]
        asked, alternative = q["candidates"]
        self.assertNotIn("choice", asked)
        self.assertNotIn("external_id", alternative)
        self.assertNotIn("lat", alternative)
        self.assertEqual((asked["id"], alternative["id"]), (1, 2))
        saved = review.answer_question(c, q["question_id"], "select", choice=alternative["choice"])
        self.assertEqual(saved["visit"]["place"]["place_id"], 2)
        self.assertEqual(saved["answer"], "select")
        self.assertEqual(review.inbox(c)["history"][0]["name"], alternative["name"])
        [(features, label)] = calibrate.examples(c)
        self.assertEqual((features["name"], label), (alternative["name"], 1))
        self.assertEqual(c.execute("SELECT top_place_id FROM visit_resolutions "
                                   "WHERE created_by!='user' AND visit_id=1").fetchone()[0], 1)
        c.execute("DELETE FROM review_questions")
        c.execute("DELETE FROM visit_resolutions")
        corrections.reproject(c, reconcile.ALGO)
        self.assertEqual(ask.visit_place(c, 1), saved["visit"]["place"])

    def test_directory_refresh_preserves_the_label_that_was_judged(self):
        for action in ("confirm", "reject", "select"):
            with self.subTest(action=action):
                c = fixture()
                self.addCleanup(c.close)
                reconcile.reconcile_all(c)
                q = review.inbox(c, kind="place")["question"]
                pid = 2 if action == "select" else 1
                picked = q["candidates"][pid - 1]
                if action == "reject":
                    # Simulate a question written before subjects were stored.
                    c.execute("UPDATE review_questions SET subject=NULL WHERE id=?", (q["question_id"],))
                result = review.answer_question(c, q["question_id"], action, choice=picked.get("choice"))
                with c:
                    c.execute("UPDATE places SET name='Another name', names_json='[]' WHERE id=?", (pid,))
                    c.execute("DELETE FROM review_questions")
                    c.execute("DELETE FROM visit_resolutions WHERE created_by='user'")
                    corrections.reproject(c, reconcile.ALGO)
                self.assertEqual(ask.visit_place(c, 1), result["visit"]["place"])
                self.assertEqual(review.inbox(c)["history"][0]["name"], picked["name"])
                if action == "reject":
                    self.assertEqual(ask.visit_place(c, 1)["rejected"], picked["name"])
                else:
                    cards, _ = ask.venue_cards(c, picked["name"])
                    self.assertIn(1, [card["visit_id"] for card in cards])

    def test_choice_must_still_be_offered_for_the_same_question_and_photos(self):
        c = fixture()
        self.addCleanup(c.close)
        reconcile.reconcile_all(c)
        def option():
            q = review.inbox(c, kind="place")["question"]
            return q["question_id"], q["candidates"][1]["choice"]
        qid, choice = option()
        sign = review.inbox(c, kind="sign")["question"]
        for i, action, key in ((qid, "select", None), (qid, "confirm", choice),
                               (qid, "select", "f" * 64), (sign["question_id"], "select", choice)):
            with self.assertRaises(ValueError):
                review.answer_question(c, i, action, choice=key)
        for sql in ("UPDATE places SET name='Changed' WHERE id=2",
                    "DELETE FROM visit_media WHERE media_id=100",
                    "DELETE FROM visit_place_candidates WHERE place_id=2"):
            _, key = option()
            with c:
                c.execute(sql)
            with self.assertRaisesRegex(ValueError, "candidate changed"):
                review.answer_question(c, qid, "select", choice=key)
        self.assertFalse(review.inbox(c)["history"])
        self.assertEqual(review.inbox(c, kind="place")["question"]["question_id"], qid)

    def test_rerank_never_reuses_question_id(self):
        c = fixture()
        reconcile.reconcile_all(c)
        old = c.execute("SELECT id FROM review_questions WHERE visit_id=1").fetchone()[0]
        c.execute("UPDATE visit_place_candidates SET distance_m=CASE place_id WHEN 1 THEN 45 ELSE 40 END "
                  "WHERE visit_id=1")
        reconcile.reconcile_all(c)
        new, pid = c.execute("SELECT id,place_id FROM review_questions WHERE visit_id=1").fetchone()
        self.assertNotEqual(new, old)
        self.assertEqual(pid, 2)
        with self.assertRaises(ValueError):
            review.answer_question(c, old, "confirm")
        c.execute("UPDATE visit_resolutions SET top_place_id=1 WHERE visit_id=1")
        c.commit()
        with self.assertRaisesRegex(ValueError, "candidate changed"):
            review.answer_question(c, new, "confirm")
        self.assertEqual(c.execute("SELECT count(*) FROM corrections").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT status FROM review_questions WHERE id=?", (new,)).fetchone()[0], "open")

    def test_top_place_renamed_since_question_was_asked(self):
        c = fixture()
        self.addCleanup(c.close)
        reconcile.reconcile_all(c)
        q = review.inbox(c, kind="place")["question"]
        with c:
            c.execute("UPDATE places SET name='New listing' WHERE id=1")
        for action in ("confirm", "reject"):
            with self.assertRaisesRegex(ValueError, "candidate changed"):
                review.answer_question(c, q["question_id"], action)
        self.assertFalse(review.inbox(c)["history"])

    def test_one_winner_across_connections(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "test.db"
            c = db.connect(path)
            db.init_schema(c)
            build_store(c)
            barrier = threading.Barrier(2)

            def answer(action):
                other = db.connect(path)
                try:
                    barrier.wait(timeout=5)
                    return review.answer_question(other, 10, action)["ok"]
                except ValueError:
                    return False
                finally:
                    other.close()

            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(pool.map(answer, ["confirm", "reject"])), [False, True])
            self.assertEqual(c.execute("SELECT count(*) FROM corrections").fetchone()[0], 1)
            c.close()

    def test_regroup_hold_split_and_merge_until_named(self):
        for split in (True, False):
            with self.subTest(split=split):
                c = fixture()
                corrections.record(c, 1, "confirm", {}, 1)
                if split:
                    c.execute("UPDATE visit_media SET visit_id=2 WHERE media_id=100")
                else:
                    corrections.record(c, 2, "confirm", {}, 2)
                    c.execute("UPDATE visit_media SET visit_id=1 WHERE visit_id=2")
                stats = corrections.reproject(c, reconcile.ALGO)
                self.assertEqual(stats["ambiguous_visits"], 2 if split else 1)
                self.assertEqual(stats["projected"], 0)
                reconcile.reconcile_all(c)
                qs = c.execute("SELECT id,kind FROM review_questions WHERE visit_id=1").fetchall()
                self.assertEqual([q["kind"] for q in qs], ["regroup"])
                review.answer_question(c, qs[0]["id"], "name", "Synthetic Cafe")
                c.execute("DELETE FROM review_questions")
                c.execute("DELETE FROM visit_resolutions")
                corrections.reproject(c, reconcile.ALGO)
                self.assertEqual(c.execute("SELECT status FROM visit_resolutions WHERE visit_id=1").fetchone()[0],
                                 "named")

    def test_upgrade_retains_answer_and_high_water_mark(self):
        c = sqlite3.connect(":memory:")
        c.executescript(db.SCHEMA)
        c.execute("INSERT INTO review_questions(id,visit_id,question,status,answer,created_by) "
                  "VALUES (37,1,'Synthetic?','answered','{}','manual')")
        migrations.migrate(c)
        self.assertEqual(c.execute("SELECT id,status,answer FROM review_questions").fetchone(), (37, "answered", "{}"))
        c.execute("DELETE FROM review_questions")
        row = c.execute("INSERT INTO review_questions(visit_id,question,created_by) VALUES (1,'New?','manual')")
        self.assertGreater(row.lastrowid, 37)
