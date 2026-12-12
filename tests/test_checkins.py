"""Independent references for evaluating the offline place guesses."""
from unittest import TestCase

from crumbs import checkins, foursquare
from test_ask_review import build_store
from test_reconcile import _store
from crumbs.timeutil import utc_ms


def fixture():
    c = _store()
    c.execute("DELETE FROM source_imports")
    build_store(c)
    c.execute("UPDATE visits SET started_utc=datetime(started_at,'-9 hours'), ended_utc=datetime(ended_at,'-9 hours')")
    c.execute("UPDATE places SET names_json='[\"Synthetic BBQ\"]'")
    c.execute("UPDATE visit_resolutions SET status='candidate-strong'")
    c.commit()
    return c


def add(c, key="one", name="Synthetic BBQ", when="2025-11-24 02:30:00", venue="a", lat=35.0116):
    item = {"id": key, "createdAt": utc_ms(when) // 1000, "timeZoneOffset": 540,
            "venue": {"id": venue, "name": name, "location": {"lat": lat, "lng": 135.7681}}}
    with c:
        foursquare._store(c, [foursquare._record(item)], 1)


class ComparisonTests(TestCase):
    def test_boundary_alternate_name_and_unchanged_unknown(self):
        c = fixture()
        add(c)
        add(c, "two", when="2025-11-25 03:15:00")
        out = checkins.evaluate(c)["food"]
        self.assertEqual(out, {"references": 2, "with_candidates": 1, "candidate_recall": 0.5,
                               "top1_agreement": 0.5, "abstentions": 1, "answered_agreement": 1,
                               "strong": 1, "strong_agreement": 1})

    def test_excludes_ambiguous_venues_or_stops(self):
        c = fixture()
        add(c)
        add(c, "two", venue="b")
        self.assertEqual(checkins.evaluate(c)["ambiguous_visits"], 1)
        self.assertEqual(checkins.evaluate(c)["all"]["references"], 0)
        c.execute("UPDATE visits SET started_utc='2025-11-24 02:30:00', ended_utc='2025-11-24 02:35:00' WHERE id=2")
        self.assertEqual(checkins.evaluate(c)["ambiguous_visits"], 2)

    def test_separate_visits_time_and_gps_are_required(self):
        c = fixture()
        add(c, lat=36)
        add(c, "two", when="2025-11-24 02:29:59")
        self.assertEqual(checkins.matches(c), ({}, {}))
        self.assertIsNone(checkins.evaluate(c)["all"]["strong_agreement"])


class EvidenceTests(TestCase):
    def test_inferred_name_is_searchable_and_confirmation_stays_separate(self):
        from crumbs import agent, ask, reconcile, review

        c = fixture()
        add(c, name="Synthetic Lantern")
        result = reconcile.reconcile_all(c)
        self.assertEqual(result["checkins"], {"linked": 1, "ambiguous_visits": 0})
        before = checkins.evaluate(c)
        answer = ask.ask(c, "What did I eat at Synthetic Lantern?")
        self.assertEqual(answer["results"][0]["place"]["status"], "candidate-checkin")
        self.assertIn("nearby check-in", answer["answer"])
        self.assertEqual(agent.Tools(c).visits_at_place("Lantern")["visits"][0]["visit_id"], 1)
        q = c.execute("SELECT id FROM review_questions WHERE kind='checkin'").fetchone()[0]
        card = review.answer_question(c, q, "confirm")["visit"]
        self.assertEqual(card["place"]["status"], "confirmed")
        self.assertEqual(card["checkin"]["gap_s"], 1800)
        self.assertEqual(checkins.evaluate(c), before)

    def test_reject_preserves_observation_and_stale_checkin_cannot_be_confirmed(self):
        from crumbs import ask, reconcile, review

        c = fixture()
        add(c, name="Synthetic Lantern")
        reconcile.reconcile_all(c)
        q = c.execute("SELECT id FROM review_questions WHERE kind='checkin'").fetchone()[0]
        add(c, name="Synthetic Bell")
        with self.assertRaisesRegex(ValueError, "check-in changed"):
            review.answer_question(c, q, "confirm")
        reconcile.reconcile_all(c)
        q = c.execute("SELECT id FROM review_questions WHERE kind='checkin'").fetchone()[0]
        review.answer_question(c, q, "reject")
        self.assertIsNone(checkins.evidence(c, 1))
        reconcile.reconcile_all(c)
        self.assertIsNone(checkins.evidence(c, 1))
        self.assertNotEqual(ask.visit_place(c, 1)["name"], "Synthetic Bell")
        self.assertEqual(c.execute("SELECT count(*) FROM checkins").fetchone()[0], 1)
