"""Stale clients, conflicting regroupings and migration on synthetic data."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import threading
from unittest import TestCase

from crumbs import corrections, db, migrations, reconcile, review
from test_ask_review import build_store
import test_reconcile

# Use the same competing places as the ranking tests.
def fixture():
    return test_reconcile.QueueTests().build()


class ReviewIdentityTests(TestCase):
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
