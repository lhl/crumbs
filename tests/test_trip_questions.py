"""Owner timeline answers over generated stops, independent of a hosted model."""
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from crumbs import agent, ask, checkins, history, itinerary, lodging, photo_search, segments, trip_names
from test_checkins import add, fixture
from test_history import add_trip
from test_itinerary import calendar, event
from test_lodging import add_night


class TripQuestions(TestCase):
    def test_recurring_dishes_stay_local_with_dates_and_membership(self):
        with self.c:
            self.c.execute("UPDATE classifications SET labels_json=? WHERE media_id=2",
                           (json.dumps({"category": "food"}),))
            self.c.execute("UPDATE extractions SET data_json=?", (json.dumps({
                "dish_candidates": [{"name": "Rice bowl", "basis": "seen"}]}),))
        chat = Mock(side_effect=AssertionError("owner history stays local"))
        for phrase in ("What dishes appear most often?", "Most photographed dishes", "Show repeated dishes",
                       "What dishes do I eat most often?", "Which dishes have I photographed more than once?"):
            result = agent.run_agent(self.c, phrase, chat=chat)
            self.assertFalse(result["agent"]["used"])
            self.assertEqual(result["dishes"][0]["dates"], 3)
            self.assertIn("cannot show who ate", result["answer"])
            self.assertEqual(result["evidence"]["media"], [3, 1])
        private = agent.run_agent(self.c, "My repeated dish names", owner=False, chat=chat)
        self.assertNotIn("dishes", private)
        self.assertNotIn("Rice bowl", str(private))
        chat.assert_not_called()
        for question in ("Repeated dishes in 2025", "Which dishes show up in my photos most often in 2025-11?",
                         "Repeated dishes on trip #5", "Recurring dishes in 2025 on my last trip"):
            result = ask.ask(self.c, question)
            self.assertEqual(result["dishes"][0]["dates"], 2)
            self.assertEqual(result["evidence"]["media"], [2, 1])
            params = {k: [v] for k, v in result["dish_filters"].items()}
            search = photo_search.PhotoSearch()
            item, = search.read(self.c, params)["items"]
            self.assertEqual(item["dish"], result["dishes"][0])
            page = search.read(self.c, dict(params, dish=[item["dish"]["id"]]))
            self.assertEqual([row["media_id"] for row in page["items"]], [2, 1])
        for unsupported in ("Repeated dishes in 2025-13", "Recurring dishes in 2026", "Repeated dishes in Unknown",
                            "Show vegan repeated dishes", "Repeated dishes on trip #7"):
            self.assertEqual(ask.ask(self.c, unsupported)["status"], "unknown")

    def test_recurring_dishes_reject_stale_trip_and_invalid_period(self):
        search = photo_search.PhotoSearch()
        trip = trip_names.titles(self.c)[5]["key"]
        params = {"scope": ["recurring"], "trip": [trip]}
        self.assertEqual(search.read(self.c, params)["trip_name"], "Tea trail")
        self.c.execute("DELETE FROM trip_visits WHERE visit_id=1")
        with self.assertRaises(LookupError):
            search.read(self.c, params)
        for bad in ({"scope": ["recurring"], "trip": ["5"]}, {"scope": ["recurring"], "period": ["2025-13"]},
                    {"period": ["2025"]}, {"scope": ["all"], "trip": [trip]}):
            with self.assertRaises(ValueError):
                search.read(self.c, bad)

    def test_checkin_stops_are_limited_to_trip_evidence(self):
        with self.c:
            self.c.execute("UPDATE trips SET started_utc='2025-11-24 02:00:00',ended_utc='2025-11-25 04:00:00'")
        add(self.c, key="outsider", when="2025-11-24 01:59:59", name="Tea", lat=36)
        add(self.c, key="first", when="2025-11-24 02:00:00", name="Tea", lat=36)
        add(self.c, key="second", when="2025-11-24 02:01:05", name="Tea", lat=36)
        result = ask.ask(self.c, "Check-in stops with multiple check-ins at Tea during my latest trip")
        self.assertEqual(result["evidence"]["trips"], [5])
        self.assertEqual(result["checkin_filters"]["trip"], trip_names.titles(self.c)[5]["key"])
        self.assertEqual(len(result["evidence"]["checkins"]), 2)
        self.assertNotIn("10:59:59", result["answer"])

    def test_shortlist_uses_current_venue_choices_within_one_trip(self):
        from crumbs import venue_preferences

        with self.c:
            self.c.execute("UPDATE trips SET started_utc='2025-11-24 02:00:00',ended_utc='2025-11-25 04:00:00'")
        add(self.c)
        add(self.c, "two", when="2024-01-02 01:02:03")
        item, = checkins.owner_timeline(self.c, {"view": ["venues"]})["items"]
        venue_preferences.change(self.c, item["id"], item["preference"]["key"], False, True)
        answer = ask.ask(self.c, "Places I liked in Kyoto on my latest trip")
        self.assertEqual(answer["evidence"]["trips"], [5])
        self.assertEqual(answer["checkin_venues"][0]["count"], 1)
        self.assertEqual(answer["checkin_filters"], {"view": "venues", "area": "Kyoto", "preference": "liked",
                                                     "trip": trip_names.titles(self.c)[5]["key"]})
        self.assertEqual(ask.ask(self.c, "My shortlist on trip #5")["status"], "unknown")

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

    def test_overnight_and_flight_queries_respect_trip_membership(self):
        itinerary.import_bytes(self.c, calendar(
            event("during", "ZZ012 JFK to LHR", ":20251124T060000Z", ":20251124T160000Z"),
            event("earlier", "ZZ010 HND to ITM")).encode(), tripit=True)
        with self.c:
            self.c.execute("INSERT INTO trips(id,name,started_at,ended_at,created_by) VALUES "
                           "(9,'Later','2026-01-20 12:00:00','2026-01-20 13:00:00','synthetic')")
            self.c.execute("INSERT INTO trip_visits VALUES (9,3)")
        for query in ("Where did I stay on my first trip?", "My stays on trip #5", "My hotel during my trip to Kyoto",
                      "On my trip called Tea trail, where did I stay?"):
            with self.subTest(query=query):
                answer = agent.run_agent(self.c, query, chat=Mock(side_effect=AssertionError("no remote model")))
                self.assertEqual(answer["evidence"]["trips"], [5])
                self.assertEqual(answer["lodging"][0]["night"], "2025-11-24")
                self.assertEqual(answer["status"], "unknown")
        key = answer["lodging"][0]["key"]
        saved = lodging.review(self.c, key, 0, "stay", "Tea Loft")
        self.assertEqual(ask.ask(self.c, "Where did I stay on trip #5?")["status"], "answered")
        self.assertFalse(ask.ask(self.c, "Where did I stay on my last trip?")["lodging"])
        lodging.review(self.c, key, saved["revision"], "dismiss")
        self.assertFalse(ask.ask(self.c, "My stays on trip #5")["lodging"])
        ambiguous = ask.ask(self.c, "Where did I stay on my trip?")
        self.assertEqual(len(ambiguous["trips"]), 2)
        self.assertNotIn("lodging", ambiguous)
        self.assertNotIn("lodging", ask.ask(self.c, "Where did I stay on trip #7?"))
        flights = ask.ask(self.c, "Flights from JFK on my trip called Tea trail")
        self.assertEqual([e["flight_number"] for e in flights["flights"]], ["ZZ012"])
        self.assertIn("overlap in time", flights["answer"])
        self.assertFalse(ask.ask(self.c, "Flights on my latest trip")["flights"])

    def test_checkin_interval_includes_both_ends_and_unlinked_stops(self):
        for n, stamp in enumerate(("2025-11-24 02:59:59", "2025-11-24 03:00:00",
                                   "2025-11-25 04:00:00", "2025-11-25 04:00:01")):
            add(self.c, key=f"test{n}", name=f"Shop {n}", venue="same", when=stamp, lat=10)
        with self.c:
            self.c.execute("UPDATE checkin_observations SET offset_min=-300 WHERE venue_id='same'")
        page = history.read(self.c, {"trip": ["5"]})
        self.assertEqual(page["checkins_in_window"], 3)  # includes the simulated lodging check-in
        by_day = {item["day"]: item for item in page["trip_days"]}
        self.assertEqual(by_day["2025-11-23"],
                         {"day": "2025-11-23", "stops": 0, "photos": 0, "checkins": 1, "nights": 0})
        self.assertEqual(by_day["2025-11-24"]["nights"], 1)
        detail = history.read(self.c, {"trip": ["5"], "on": ["2025-11-23"]})
        self.assertEqual(detail["trip_key"], page["trip_key"])
        self.assertEqual(detail["stops"], [])
        only, = detail["trip_day"]["checkins"]
        self.assertEqual((only["name"], only["time"], only["offset_min"]), ("Shop 1", "2025-11-23 22:00:00", -300))
        self.assertEqual(set(only), {"id", "name", "category", "time", "checked_utc", "offset_min", "provider"})
        self.assertFalse(detail["lodging"]["nights"])
        self.assertNotIn("trip_name", detail)
        self.assertNotIn("plans", detail)
        response = agent.run_agent(self.c, "Check-ins at Shop during my latest trip?",
                                   chat=Mock(side_effect=AssertionError("must be local")))
        self.assertEqual([r["name"] for r in response["checkins"]], ["Shop 2", "Shop 1"])
        self.assertIsNone(response["checkins"][0]["visit_id"])
        self.assertEqual(response["checkins"][1]["time"][:10], "2025-11-23")
        self.assertEqual(response["evidence"]["trips"], [5])
        params = {k: [v] for k, v in response["checkin_filters"].items()}
        self.assertEqual(params["trip"], [page["trip_key"]])
        with patch.object(checkins, "PAGE_SIZE", 1):
            first = checkins.timeline(self.c, params)
            self.assertEqual(first["total"], 2)
            self.assertEqual(first["items"][0]["at_venue"], 4)
            second = checkins.timeline(self.c, {**params, "offset": [str(first["next"])]})
            self.assertEqual(second["items"][0]["name"], "Shop 1")
        with self.assertRaises(ValueError):
            checkins.timeline(self.c, {"trip": ["5"]})
        self.c.execute("UPDATE trips SET ended_utc=NULL")
        result = ask.ask(self.c, "Check-ins on trip #5")
        self.assertIn("no usable UTC", result["answer"])
        self.assertFalse(result["checkins"])
        self.c.execute("DELETE FROM trip_visits WHERE visit_id=2")
        with self.assertRaisesRegex(LookupError, "trip changed"):
            checkins.timeline(self.c, params)

    def test_selected_trip_date_is_scoped_and_handles_missing_time_information(self):
        c = self.c
        add(c, key="utc", venue="utc", name="UTC Station", when="2025-11-24 04:00:00")
        with c:
            c.execute("UPDATE checkin_observations SET offset_min=NULL WHERE venue_id='utc'")
            c.execute("UPDATE visits SET local_date='2025-11-24' WHERE id IN (2,3)")
        params = {"trip": ["5"], "on": ["2025-11-24"]}
        with patch.object(history, "PAGE_SIZE", 1):
            first = history.read(c, params)
            second = history.read(c, {**params, "offset": ["1"]})
        self.assertEqual((first["total"], first["next"], second["next"]), (2, 1, None))
        self.assertEqual([p["stops"][0]["visit_id"] for p in (first, second)], [1, 2])
        self.assertNotIn("trip_day", second)
        self.assertNotIn("lodging", second)
        self.assertEqual(len(first["lodging"]["nights"]), 1)
        self.assertFalse(first["lodging"]["other_checkins"])
        event = next(r for r in first["trip_day"]["checkins"] if r["name"] == "UTC Station")
        self.assertIsNone(event["offset_min"])
        self.assertEqual(event["time"], event["checked_utc"])
        with patch.object(lodging, "_photos", side_effect=AssertionError("no night on this date")):
            self.assertFalse(lodging.evidence(c, 5, night_date="2025-11-25")["nights"])
        for invalid in ({"on": ["2025-11-24"]}, {"trip": ["5"], "on": ["2025-11-24", "2025-11-25"]},
                        {"day": ["2025-11-24"], "on": ["2025-11-24"]}, {"trip": ["5"], "on": ["20251124"]}):
            with self.assertRaises(ValueError):
                history.read(c, invalid)
        with self.assertRaises(LookupError):
            history.read(c, {**params, "on": ["2030-01-01"]})
        c.execute("UPDATE trips SET started_utc=NULL")
        self.assertIsNone(history.read(c, params)["trip_day"]["checkins"])
        self.assertIsNone(history.read(c, {"trip": ["5"]})["trip_days"][0]["checkins"])

    def test_night_evidence_survives_without_a_stop_on_the_night_date(self):
        with self.c:
            self.c.execute("UPDATE visits SET local_date='2025-11-25'")
        params = {"trip": ["5"]}
        page = history.read(self.c, params)
        self.assertEqual(page["trip_days"][0]["stops"], 0)
        self.assertEqual(page["trip_days"][0]["nights"], 1)
        detail = history.read(self.c, {**params, "on": ["2025-11-24"]})
        self.assertFalse(detail["stops"])
        self.assertEqual(len(detail["lodging"]["nights"]), 1)

    def test_timeline_counts_observed_dates_without_changing_area_evidence(self):
        add(self.c, key="offset", name="Hidden station", when="2025-11-24 03:05:00", lat=35.01)
        with self.c:
            self.c.execute("UPDATE checkin_observations SET offset_min=-300 WHERE external_id='offset'")
        chat = Mock(side_effect=AssertionError("owner history stays local"))
        answer = agent.run_agent(self.c, "My trips on 2025-11-23", chat=chat)
        chat.assert_not_called()
        self.assertNotIn("Hidden station", json.dumps(answer))
        row, = answer["trips"]
        self.assertEqual((row["day_count"], row["first"], row["last"]), (3, "2025-11-24", "2025-11-25"))
        self.assertEqual((row["checkins"], row["nights"]), (2, 1))
        self.assertEqual(row["days"][1], {"day": "2025-11-23", "checkins": 1, "nights": 0,
                                          "stops": 0, "photos": 0, "areas": []})
        self.assertIn("0 stops · 1 check-in", answer["answer"])
        self.assertFalse(ask.ask(self.c, "My trips to Kyoto on 2025-11-23")["trips"])
        self.c.execute("UPDATE trips SET ended_utc=NULL")
        self.assertIsNone(ask.ask(self.c, "My first trip")["trips"][0]["checkins"])

    def test_repeated_date_is_one_entry_and_keeps_first_seen_order(self):
        with self.c:
            self.c.execute("INSERT INTO trip_visits VALUES(5,3)")
            self.c.execute("UPDATE visits SET local_date='2025-11-24' WHERE id=3")
        result = ask.ask(self.c, "Trip #5")["trips"][0]
        self.assertEqual([d["day"] for d in result["days"]], ["2025-11-24", "2025-11-25"])
        self.assertEqual(result["day_count"], 2)
        self.assertEqual(result["days"][0]["stops"], 2)
        self.assertEqual(result["days"][0]["photos"], 2)
        self.assertEqual(result["last"], "2025-11-24")
