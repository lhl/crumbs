"""Observed check-ins with several possible photo associations."""
import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import ask, checkin_overlaps, checkins, history, reconcile, review
from test_checkins import add, fixture


def split(c):
    # The 30-minute margins meet at 04:30 UTC.
    c.execute("""UPDATE visits SET started_utc='2025-11-24 05:00:00',ended_utc='2025-11-24 05:10:00',
                 started_at='2025-11-24 14:00:00',ended_at='2025-11-24 14:10:00' WHERE id=2""")
    add(c, "second", "Fictional Mall", "2025-11-24 04:30:00", venue="omit-mall")


class OverlapTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def page(self, **filters):
        return checkins.owner_timeline(self.c, {"photos": ["overlap"], **{k: [v] for k, v in filters.items()}})

    def counts(self, **filters):
        counts = checkins.owner_timeline(
            self.c, {"view": ["stops"], **{k: [v] for k, v in filters.items()}})["stop_counts"]
        self.assertEqual(counts["near_photo_stop"], sum(counts["overlap_reasons"].values()))
        return {k: n for k, n in counts["overlap_reasons"].items() if n}

    def test_ambiguous_even_with_one_filtered_result(self):
        c = self.c
        add(c, "first", "Tea", "2025-11-24 03:00:00", venue="omit-tea")
        add(c, "second", "Cake", "2025-11-24 04:15:00", venue="omit-cake")
        linked = checkins.link(c)
        c.commit()
        self.assertEqual(linked, {"linked": 0, "ambiguous_visits": 1})
        before = c.total_changes
        self.assertEqual(self.counts(), {"venues": 2})
        self.assertEqual(self.counts(q="Cake"), {"venues": 1})
        self.assertEqual(self.page(view="venues")["total"], 2)
        self.assertEqual(self.page(venue_at="1")["total"], 1)
        item, = self.page(q="Tea")["items"]
        self.assertIsNone(item["visit_id"])
        overlap = item["overlap"]
        self.assertEqual(overlap["reason"], "venues")
        self.assertEqual(overlap["stops"][0]["venues"], 2)
        self.assertEqual(overlap["stops"][0]["phase"], "during")
        self.assertNotIn("Cake", str(item))
        self.assertNotIn("omit-", str(item))
        self.assertNotIn("overlap", checkins.timeline(c, {})["items"][0])
        self.assertNotIn("other_checkins", ask.visit_card(c, 1))
        other = history.read(c, {"visit": ["1"]})["stops"][0]["evidence"]["other_checkins"]
        self.assertEqual([p["name"] for p in other], ["Tea", "Cake"])
        self.assertEqual((other[1]["gap_s"], other[1]["phase"]), (900, "after"))
        self.assertEqual((other[1]["time"], other[1]["offset_min"]), ("2025-11-24 13:15:00", 540))
        for private in ("omit-", "venue_id", "external_id", '"lat"', '"lon"'):
            self.assertNotIn(private, json.dumps([item, other]))
        self.assertIsNone(ask.visit_card(c, 1)["checkin"])
        self.assertEqual(c.total_changes, before)
        self.assertFalse(c.in_transaction)

    def test_two_stops_compete_right_at_the_time_limit(self):
        c = self.c
        split(c)
        self.assertEqual(self.counts(), {"stops": 1})
        item, = self.page()["items"]
        choice = item["overlap"]
        self.assertEqual(choice["total"], 2)
        self.assertEqual([s["phase"] for s in choice["stops"]], ["after", "before"])
        for vid in (1, 2):
            self.assertEqual(checkin_overlaps.for_visit(c, vid)[0]["reason"], "stops")
        add(c, "first", "Other", "2025-11-24 03:12:34", venue="omit-other")
        self.assertEqual(self.counts(), {"venues": 1, "both": 1})
        self.assertEqual(checkin_overlaps.for_visit(c, 2)[0]["reason"], "both")
        with patch.object(checkins, "PAGE_SIZE", 1):
            self.assertEqual(self.page()["next"], 1)
            self.assertEqual(self.page(offset="1")["items"][0]["overlap"]["reason"], "venues")
        c.execute("UPDATE visits SET started_utc='2025-11-24 05:00:01' WHERE id=2")
        self.assertEqual(self.counts(), {"venues": 2})
        self.assertEqual(checkin_overlaps.for_visit(c, 2), [])

    def test_same_venue_competition_repeats_and_pending_are_separate(self):
        c = self.c
        split(c)
        add(c, "first", "Other", "2025-11-24 03:12:34", venue="omit-mall")
        self.assertEqual(self.counts(), {"competing": 1, "stops": 1})
        c.execute("UPDATE visits SET started_utc=NULL WHERE id=2")
        self.assertEqual(self.counts(), {"repeat": 1, "pending": 1})
        checkins.link(c)
        self.assertEqual(self.counts(), {"repeat": 1})
        self.assertEqual([r["name"] for r in checkin_overlaps.for_visit(c, 1)], ["Fictional Mall"])
        self.assertEqual(self.page()["total"], 1)
        self.assertEqual(checkin_overlaps.for_visit(c, 2), [])

    def test_rejection_is_specific_to_one_pair(self):
        c = self.c
        add(c, "second", "Fictional Mall", "2025-11-24 04:30:00", venue="omit-mall")
        reconcile.reconcile_all(c)
        self.assertFalse(self.counts())
        self.assertEqual(checkin_overlaps.for_visit(c, 1), [])
        qid = review.inbox(c, kind="checkin")["question"]["question_id"]
        review.answer_question(c, qid, "reject")
        self.assertEqual(self.counts(), {"rejected": 1})
        self.assertEqual(checkin_overlaps.for_visit(c, 1)[0]["reason"], "rejected")
        split(c)
        self.assertEqual(self.counts(), {"stops": 1})
        self.assertEqual([s["rejected"] for s in self.page()["items"][0]["overlap"]["stops"]], [True, False])
        self.assertEqual(checkin_overlaps.for_visit(c, 2)[0]["reason"], "stops")
