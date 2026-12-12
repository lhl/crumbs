"""Owner confirmations for entire booking versions, using synthetic property names."""
from contextlib import closing
import json
from pathlib import Path
from unittest import TestCase

from crumbs import ask, db, itinerary, lodging, plan_reviews
from crumbs.sources import removal
from test_itinerary import calendar, event


def booking(conn, *, revision=0, checkout=25, cancelled=False):
    events = []
    for key, day in (("in", 24), ("out", checkout)):
        extra = "GEO:35.0116;135.7681\n"
        if key == "out" and cancelled:
            extra += "STATUS:CANCELLED\n"
        events.append(event(key, f"Check-{key}: Lantern Inn", f";VALUE=DATE:202511{day}",
                            f";VALUE=DATE:202511{day + 1}", extra=extra, sequence=revision))
    itinerary.import_bytes(conn, calendar(*events).encode(), tripit=True)


class PlanReviewTests(TestCase):
    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(Path(":memory:"))))
        db.init_schema(self.conn)
        booking(self.conn)

    def current(self):
        plan, = lodging.overview(self.conn)["scheduled"]
        return plan["review"]

    def save(self, review, decision):
        return plan_reviews.review(self.conn, review["key"], review["revision"], decision)

    def test_decisions_are_separate_from_tracks_and_do_not_overwrite_observations(self):
        c = self.conn
        before = itinerary.events(c)
        initial = self.current()
        self.assertEqual((initial["revision"], initial["decision"]), (0, None))
        with self.assertRaises(ValueError):
            plan_reviews.review(c, initial["key"], False, "stay")
        with self.assertRaises(plan_reviews.StalePlan):
            self.save(initial, "clear")
        accepted = self.save(initial, "stay")
        self.assertEqual(accepted["decision"], "stay")
        self.assertEqual(self.save(accepted, "stay"), accepted)
        self.assertEqual(self.current(), accepted)
        self.assertIn("You confirmed this stay", ask.ask(c, "My planned stays")["answer"])
        with self.assertRaises(plan_reviews.StalePlan):
            self.save(initial, "dismiss")
        self.assertEqual(lodging.evidence(c)["nights"], [])
        declined = self.save(accepted, "dismiss")
        self.assertEqual(declined["decision"], "dismiss")
        self.assertIn("Different or cancelled", ask.ask(c, "My planned stays")["answer"])
        cleared = self.save(declined, "clear")
        self.assertEqual(self.current(), cleared)
        self.assertIsNone(cleared["decision"])
        self.assertIn("Stay unverified", ask.ask(c, "My planned stays")["answer"])
        self.assertEqual(itinerary.events(c), before)
        self.assertEqual(c.execute("SELECT count(*) FROM plan_stay_reviews").fetchone()[0], 3)
        self.assertEqual(c.execute("SELECT count(*) FROM lodging_reviews").fetchone()[0], 0)

    def test_new_version_detaches_prior_decision_and_protects_the_original_import(self):
        c = self.conn
        preview = removal.remove(c, 1)
        accepted = self.save(self.current(), "stay")
        self.assertTrue(removal.remove(c, 1)["blocked"])
        booking(c, revision=1, checkout=26)
        self.assertIsNone(self.current()["decision"])
        self.assertEqual(ask.ask(c, "Where did I stay?")["lodging"], [])
        self.assertNotEqual(accepted["key"], self.current()["key"])
        with self.assertRaises(plan_reviews.StalePlan):
            self.save(accepted, "dismiss")
        old, = lodging.overview(c)["detached_plans"]
        self.assertEqual((old["review"], old["departure"], old["name"]), (accepted, "2025-11-25", "Lantern Inn"))
        self.assertNotIn("event_key", json.dumps(old))
        self.assertTrue(removal.remove(c, 1)["blocked"])
        self.save(accepted, "clear")
        self.assertFalse(lodging.overview(c)["detached_plans"])
        with self.assertRaises(ValueError):
            removal.remove(c, 1, preview["confirmation"])
        now = removal.remove(c, 1)
        self.assertFalse(now["blocked"])
        removal.remove(c, 1, now["confirmation"])
        self.assertIsNone(self.current()["decision"])
        self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())

    def test_confirmed_interval_answers_night_questions_without_tracks(self):
        c = self.conn
        booking(c, revision=1, checkout=27)
        self.assertEqual(ask.ask(c, "Where did I stay?")["status"], "unknown")
        saved = self.save(self.current(), "stay")
        for query in ("My last confirmed stay in Kyoto", "When did I stay at Lantern Inn?",
                      "Where did I stay in Japan in November 2025?"):
            out = ask.ask(c, query)
            self.assertEqual(out["status"], "answered")
            self.assertEqual(out["lodging"][0]["night"], "2025-11-26")
            self.assertEqual(len(out["evidence"]["plans"]), 2)
            self.assertEqual(out["evidence"]["nights"], [])
            self.assertNotIn("lat", out["lodging"][0])
            self.assertIn("3 confirmed · 0 possible", out["answer"])
        self.assertEqual(ask.ask(c, "My first stay")["lodging"][0]["night"], "2025-11-24")
        self.assertEqual(len(ask.ask(c, "My stays on 2025-11-25")["lodging"]), 1)
        self.assertEqual(ask.ask(c, "My stays on 2025-11-27")["lodging"], [])
        self.save(saved, "dismiss")
        self.assertEqual(ask.ask(c, "Where did I stay?")["lodging"], [])

    def test_cancellation_then_exact_replacement_restores_only_the_original_version(self):
        c = self.conn
        saved = self.save(self.current(), "dismiss")
        booking(c, revision=1, cancelled=True)
        self.assertEqual(lodging.overview(c)["scheduled"], [])
        self.assertEqual(lodging.overview(c)["detached_plans"][0]["review"], saved)
        with self.assertRaises(plan_reviews.StalePlan):
            self.save(saved, "stay")
        report = removal.remove(c, 2)
        removal.remove(c, 2, report["confirmation"])
        self.assertEqual(self.current(), saved)
        self.assertFalse(lodging.overview(c)["detached_plans"])

    def test_review_from_a_different_archive_cannot_be_applied(self):
        with closing(db.connect(Path(":memory:"))) as other:
            db.init_schema(other)
            booking(other)
            wrong = lodging.overview(other)["scheduled"][0]["review"]
            with self.assertRaises(plan_reviews.StalePlan):
                self.save(wrong, "stay")
