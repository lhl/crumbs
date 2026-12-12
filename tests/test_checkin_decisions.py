"""An owner judges a particular check-in version against a particular set of photos."""
import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import ask, checkins, corrections, db, history, migrations, reconcile, review
from test_checkins import fixture, add


class CheckinDecisionTests(TestCase):
    def answer(self, action):
        c = fixture()
        self.addCleanup(c.close)
        add(c, name="Old Glass Hall", venue="omit-external")
        reconcile.reconcile_all(c)
        qid = review.inbox(c, kind="checkin")["question"]["question_id"]
        review.answer_question(c, qid, action)
        return c

    def regroup(self, c):
        with c:
            c.execute("DELETE FROM review_questions")
            c.execute("DELETE FROM visit_resolutions")
            corrections.reproject(c, reconcile.ALGO)
        reconcile.reconcile_all(c)

    def test_confirmation_survives_a_competing_venue_but_is_reversible(self):
        c = self.answer("confirm")
        add(c, key="other", name="Other Hall", venue="omit-another")
        independent = checkins.evaluate(c)
        self.regroup(c)
        self.assertEqual(c.execute("SELECT count(*) FROM visit_checkins").fetchone()[0], 0)
        link = checkins.evidence(c, 1)
        self.assertEqual((link["id"], link["gap_s"], link["distance_m"]), (1, 1800, 0))
        self.assertFalse(link["superseded"])
        self.assertEqual(link["provenance"], "user")
        self.assertEqual(history.index(c)["places"][0]["basis"], "check-in venue")
        self.assertNotIn("omit-", json.dumps(link))
        entries = checkins.timeline(c, {"photos": ["linked"]})["items"]
        self.assertEqual([(e["id"], e["link_source"]) for e in entries], [(1, "user")])
        overlap, = checkins.timeline(c, {"photos": ["overlap"]})["items"]
        self.assertEqual(overlap["overlap"]["reason"], "confirmed")
        self.assertTrue(overlap["overlap"]["stops"][0]["reserved"])
        review.reopen(c, **review.inbox(c)["history"][0]["reopen"])
        self.assertIsNone(checkins.evidence(c, 1))
        self.assertEqual(checkins.timeline(c, {"photos": ["overlap"]})["total"], 2)
        self.assertEqual(checkins.evaluate(c), independent)

    def test_confirmation_keeps_original_version_and_reopening_uses_current_evidence(self):
        c = self.answer("confirm")
        add(c, name="New Glass Hall", venue="omit-changed")
        self.regroup(c)
        card = ask.visit_card(c, 1)
        self.assertTrue(card["checkin"]["superseded"])
        self.assertEqual(card["checkin"]["name"], "Old Glass Hall")
        self.assertEqual(card["place"]["source"], "check-in you confirmed")
        self.assertEqual(card["place"]["name"], "Old Glass Hall")
        self.assertEqual(history.index(c)["places"][0]["basis"], "check-in venue")
        self.assertEqual(ask.venue_cards(c, "New Glass Hall"), ([], []))
        self.assertEqual(ask.venue_cards(c, "Old Glass Hall")[0][0]["visit_id"], 1)
        self.assertEqual(c.execute("SELECT checkin_id FROM visit_checkins").fetchone()[0], 2)
        item, = checkins.timeline(c, {})["items"]
        self.assertIsNone(item["visit_id"])
        self.assertEqual(item["name"], "New Glass Hall")
        review.reopen(c, **review.inbox(c)["history"][0]["reopen"])
        self.assertEqual(checkins.evidence(c, 1)["name"], "New Glass Hall")
        self.assertEqual(checkins.evidence(c, 1)["provenance"], "inferred")

    def test_updated_observation_does_not_move_the_confirmed_link_to_another_stop(self):
        c = self.answer("confirm")
        add(c, name="Other", when="2025-11-25 03:00:00", venue="omit-other")
        self.regroup(c)
        self.assertIsNone(checkins.evidence(c, 2))
        self.assertTrue(checkins.evidence(c, 1)["superseded"])
        self.assertEqual(checkins.timeline(c, {"photos": ["linked"]})["total"], 0)
        self.assertEqual(checkins.timeline(c, {"photos": ["overlap"]})["items"][0]["overlap"]["reason"], "confirmed")

    def test_rejection_follows_the_same_provider_record_only(self):
        c = self.answer("reject")
        add(c, name="New Glass Hall", venue="omit-changed")
        self.regroup(c)
        self.assertIsNone(checkins.evidence(c, 1))
        self.assertEqual(checkins.timeline(c, {"photos": ["linked"]})["total"], 0)
        self.assertEqual(checkins.timeline(c, {"photos": ["overlap"]})["items"][0]["overlap"]["reason"], "rejected")
        add(c, key="other", name="New Glass Hall", venue="omit-changed", when="2025-11-24 03:15:00")
        self.regroup(c)
        self.assertEqual(checkins.evidence(c, 1)["id"], 3)
        self.assertEqual(checkins.evidence(c, 1)["provenance"], "inferred")

    def test_version_57_answers_need_no_rewrite(self):
        with patch.object(migrations, "MIGRATIONS", [m for m in migrations.MIGRATIONS if m[0] <= 57]):
            c = fixture()
            self.addCleanup(c.close)
            add(c, name="Old Glass Hall")
            checkins.link(c)
            record = {"name": "Old Glass Hall", "confirmed_checkin": True, "checkin_id": 1, "answer": "confirm"}
            with c:
                c.execute("DELETE FROM review_questions")
                corrections.record(c, 1, "name", record)
                corrections.reproject(c, reconcile.ALGO)
            before = list(map(tuple, c.execute("SELECT * FROM corrections")))
        db.init_schema(c)
        db.init_schema(c)
        self.assertEqual(list(map(tuple, c.execute("SELECT * FROM corrections"))), before)
        self.assertEqual(checkins.evidence(c, 1)["gap_s"], 1800)
        with c:
            c.execute("DELETE FROM visit_checkins")
        self.assertEqual(checkins.evidence(c, 1)["name"], "Old Glass Hall")
        self.assertIsNone(checkins.evidence(c, 1)["distance_m"])
        self.assertIsNone(checkins.evidence(c, 1)["gap_s"])
