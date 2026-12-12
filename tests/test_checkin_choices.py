"""A reviewed overlap confirms one observation and one photo set."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from crumbs import api, ask, calibrate, checkins, corrections, db, directory_review, history, reconcile, review
from test_checkins import add, fixture
from test_checkin_overlaps import split
from test_netguard import _Server


def options(c, vid):
    return history.read(c, {"visit": [str(vid)]})["stops"][0]["evidence"]["other_checkins"]


def two_stops():
    c = fixture()
    split(c)
    add(c, "first", "Tea", "2025-11-24 03:00:00", venue="omit-tea")
    return c


class CheckinChoiceTests(TestCase):
    def setUp(self):
        self.c = self.enterContext(closing(two_stops()))

    def test_link_from_inbox_persists_and_reopens(self):
        c = self.c
        before = checkins.evaluate(c)
        q = review.inbox(c, kind="place")["question"]
        self.assertEqual(q["other_checkins"], options(c, 1))
        self.assertNotIn("other_checkins", q["visit"])
        self.assertNotIn("omit-", str(q["other_checkins"]))
        tea, mall = q["other_checkins"]
        self.assertNotEqual(tea["choice"], mall["choice"])
        self.assertEqual(mall["reason"], "both")
        reply = review.answer_question(c, q["question_id"], "link", choice=mall["choice"])
        self.assertEqual(reply["answer"], "link")
        self.assertEqual(reply["visit"]["place"]["name"], mall["name"])
        self.assertEqual(reply["visit"]["checkin"]["provenance"], "user")
        self.assertEqual(calibrate.progress(c)["answers"], 0)
        self.assertEqual(options(c, 2)[0]["reason"], "confirmed")
        self.assertNotIn("choice", options(c, 2)[0])
        self.assertNotIn("choice", options(c, 1)[0])
        stored = json.loads(c.execute("SELECT answer_json FROM corrections").fetchone()[0])
        self.assertEqual((stored["asked_place_id"], stored["checkin_id"], stored["overlap_reason"]), (1, 1, "both"))
        self.assertNotIn("choice", stored)
        self.assertNotIn("omit-", str(stored))
        with c:
            c.execute("DELETE FROM review_questions")
            c.execute("DELETE FROM visit_resolutions")
            corrections.reproject(c, reconcile.ALGO)
        reconcile.reconcile_all(c)
        self.assertEqual(checkins.evaluate(c), before)
        self.assertEqual(ask.visit_place(c, 1)["name"], mall["name"])
        self.assertFalse(c.execute("SELECT 1 FROM visit_checkins").fetchone())
        self.assertEqual(checkins.timeline(c, {"photos": ["linked"]})["items"][0]["id"], mall["id"])
        action = review.inbox(c)["history"][0]
        self.assertEqual(action["status"], "confirmed check-in")
        fresh = review.reopen(c, **action["reopen"])
        self.assertFalse(c.execute("SELECT 1 FROM current_visit_checkins").fetchone())
        with self.assertRaises(ValueError):
            review.answer_question(c, fresh["question_id"], "link", choice=mall["choice"])
        review.answer_question(c, fresh["question_id"], "link", choice=options(c, 1)[0]["choice"])
        self.assertEqual(ask.visit_place(c, 1)["name"], tea["name"])

    def test_changed_evidence_wrong_archive_or_wrong_action_fails_closed(self):
        c = self.c
        choice = options(c, 1)[0]["choice"]
        other = self.enterContext(closing(two_stops()))
        directory = directory_review.page(c, 11)["items"][0]["choice"]
        for conn, id_, answer, name, key in ((other, 10, "link", None, choice), (c, 10, "link", None, directory),
                                            (c, 11, "link", None, choice), (c, 10, "link", None, "f"*64),
                                            (c, 10, "link", "tea", choice), (c, 10, "link", None, None),
                                            (c, 10, "link", None, "名"*64), (c, 10, "select", None, choice)):
            with self.assertRaises(ValueError):
                review.answer_question(conn, id_, answer, name, choice=key)
        for sql in ("UPDATE visits SET center_lat=center_lat+0.000001 WHERE id=1",
                    "UPDATE visits SET ended_utc='2025-11-24 04:00:01' WHERE id=1",
                    "UPDATE visits SET started_utc=NULL WHERE id=2",
                    "UPDATE visit_media SET visit_id=1 WHERE media_id=2",
                    "UPDATE review_questions SET subject='different' WHERE id=10"):
            c.execute(sql)
            with self.assertRaises(ValueError):
                review.answer_question(c, 10, "link", choice=choice)
            self.assertFalse(c.in_transaction)
        # A newly synced version of the other option invalidates this list.
        add(c, "second", "New name", "2025-11-24 04:30:00", venue="omit-mall")
        with self.assertRaises(ValueError):
            review.answer_question(c, 10, "link", choice=choice)
        self.assertFalse(c.execute("SELECT 1 FROM corrections").fetchone())
        self.assertNotEqual(options(c, 1)[0]["choice"], choice)

    def test_restored_photos_cannot_reclaim_a_later_confirmation(self):
        for revised in (False, True):
            with self.subTest(revised=revised), closing(two_stops()) as c:
                review.answer_question(c, 10, "link", choice=options(c, 1)[-1]["choice"])

                def regroup(extra_photo_at=None):
                    partial = extra_photo_at is not None
                    with c:
                        if partial:
                            c.execute("UPDATE visit_media SET visit_id=? WHERE media_id=3", (extra_photo_at,))
                        for table in ("review_questions", "visit_resolutions"):
                            c.execute(f"DELETE FROM {table}" + (" WHERE visit_id IN (1,3)" if partial else ""))
                        return corrections.reproject(c, reconcile.ALGO, [1, 3] if partial else None)

                # Change one photo set, confirm on the competing stop, undo the change.
                self.assertEqual(regroup(1)["ambiguous_visits"], 1)
                if revised:
                    add(c, "second", "Revised Mall", "2025-11-24 04:30:00", venue="new")
                picked = options(c, 2)[0]
                review.answer_question(c, 11, "link", choice=picked["choice"])
                for extra in (3, None):
                    self.assertEqual(regroup(extra)["ambiguous_visits"], 1)
                    self.assertIsNone(checkins.evidence(c, 1))
                    self.assertEqual(checkins.evidence(c, 2)["id"], picked["id"])
                    self.assertEqual(checkins.timeline(c, {"photos": ["linked"]})["total"], 1)
                    q = review.inbox(c, kind="regroup")["question"]
                    self.assertEqual(q["visit"]["visit_id"], 1)
                    self.assertIn("different photos", q["visit"]["review"]["question"])
                    self.assertNotIn("choice", options(c, 1)[-1])
                review.reopen(c, **review.inbox(c)["history"][0]["reopen"])
                regroup()
                self.assertFalse(c.execute("SELECT 1 FROM current_visit_checkins").fetchone())
                q = review.inbox(c, kind="regroup")["question"]
                review.answer_question(c, q["question_id"], "link", choice=options(c, 1)[-1]["choice"])
                regroup()
                self.assertEqual(checkins.evidence(c, 1)["id"], picked["id"])
                self.assertIsNone(checkins.evidence(c, 2))

    def test_competing_owner_requests_claim_an_observation_once(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "choices.db"
        with closing(db.connect(path)) as target:
            self.c.backup(target)
        with patch.dict(os.environ, CRUMBS_API_TOKEN="owner", CRUMBS_AGENT_TOKEN="agent"):
            srv = _Server(api.create_app(db.ThreadLocalConnection(path)))
        self.addCleanup(srv.close)
        headers = {"Authorization": "Bearer owner", "Content-Type": "application/json"}
        barrier = Barrier(2, timeout=5)

        def submit(vid):
            result, body = srv.request("GET", f"/v1/history?visit={vid}", headers)
            self.assertEqual(result.status, 200)
            stop = json.loads(body)["stops"][0]
            qid = stop["card"]["review"]["question_id"]
            choice = stop["evidence"]["other_checkins"][-1]["choice"]
            data = json.dumps({"answer": "link", "choice": choice})
            barrier.wait()
            return srv.request("POST", f"/v1/review/{qid}", headers, data)[0].status

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(submit, [1, 2])), [200, 400])
        with closing(db.connect(path)) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM corrections").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT count(*) FROM current_visit_checkins").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT count(*) FROM review_questions WHERE status='open'").fetchone()[0], 1)
