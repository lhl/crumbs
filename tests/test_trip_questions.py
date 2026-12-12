"""Owner timeline answers over generated stops, independent of a hosted model."""
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from crumbs import agent, ask, history, segments, trip_names
from test_checkins import fixture
from test_history import add_trip
from test_lodging import add_night


class TripQuestions(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        add_trip(self.c)
        add_night(self.c)
        segments.build(self.c)

    def test_trip_timeline_is_local_and_keeps_unresolved_areas_unknown(self):
        chat = Mock(side_effect=AssertionError("owner history stays local"))
        result = agent.run_agent(self.c, "Show my first trip timeline to Kyoto in November 2025", chat=chat)
        chat.assert_not_called()
        self.assertEqual(result["evidence"]["trips"], [5])
        row, = result["trips"]
        self.assertEqual((row["name"], row["source"], row["stops"], row["photos"]), ("Tea trail", "inferred", 2, 2))
        self.assertEqual([d["day"] for d in row["days"]], ["2025-11-24", "2025-11-25"])
        self.assertEqual(row["days"][0]["areas"], ["Kyoto"])
        for name in ("center_lat", "center_lon", "point", "night_key"):
            self.assertNotIn(name, json.dumps(result))
        with patch.object(history, "PAGE_SIZE", 1):
            for offset in ("0", "1"):
                page = history.read(self.c, {"trip": ["5"], "offset": [offset]})
                self.assertEqual(page["trip_key"], row["key"])
        with self.c:
            self.c.execute("DELETE FROM segment_visits")
        self.assertIn("area unknown", ask.ask(self.c, "my last trip")["answer"])

    def test_renames_and_changed_photo_membership(self):
        title = trip_names.titles(self.c)[5]
        trip_names.rename(self.c, 5, title["key"], 0, "Paper kites")
        trip, = ask.ask(self.c, "trip called Paper Kites")["trips"]
        self.assertEqual(trip["source"], "owner")
        self.assertEqual(trip["key"], title["key"])
        self.assertFalse(ask.ask(self.c, "Trip called Tea trail")["trips"])
        with self.c:
            self.c.execute("DELETE FROM trip_visits WHERE visit_id=1")
        row, = ask.ask(self.c, "Trip #5")["trips"]
        self.assertNotEqual(row["key"], trip["key"])
        self.assertEqual(row["source"], "inferred")
        self.assertFalse(ask.ask(self.c, "Trip called kites")["trips"])

    def test_area_and_date_must_match_the_same_stop(self):
        with self.c:
            self.c.execute("INSERT INTO trip_visits VALUES (5,3)")
        for q in ("Trips to Taipei in November 2025", "My trips to Kyoto in 2026", "trips in 2025-02-29",
                  "Trip #6", "Trip to Nowhere-Abcdef", "Trip contains anything"):
            self.assertEqual(ask.ask(self.c, q)["status"], "unknown")
        for q in ("Trips to Taipei on 2026-01-20", "My trips in Kyoto in 2025", "trip timeline in 2025-11"):
            row, = ask.ask(self.c, q)["trips"]
            self.assertEqual(row["stops"], 3)
            self.assertEqual(row["day_count"], 3)

    def test_first_last_multi_and_bounded_day_summaries(self):
        with self.c:
            self.c.execute("INSERT INTO trips(id,name,started_at,ended_at,created_by) VALUES "
                           "(9,'Later','2026-01-20 12:00:00','2026-01-20 13:00:00','synthetic')")
            self.c.execute("INSERT INTO trip_visits VALUES (9,3)")
        multiple = ask.ask(self.c, "List my trips")
        self.assertEqual(multiple["evidence"]["trips"], [9, 5])
        self.assertFalse(any(t["days"] for t in multiple["trips"]))
        self.assertEqual(ask.ask(self.c, "My latest trip")["evidence"]["trips"], [9])
        with patch("crumbs.trip_questions.LIMIT", 1):
            result = ask.ask(self.c, "My first trip")
            self.assertEqual(result["evidence"]["trips"], [5])
            self.assertIn("First 1 of 2 recorded days", result["answer"])
