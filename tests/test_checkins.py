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
