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
        review.reopen(c, **review.inbox(c)["history"][0]["reopen"])
        reopened = review.inbox(c)["question"]
        self.assertEqual(reopened["kind"], "checkin")
        self.assertEqual(reopened["visit"]["place"]["status"], "candidate-checkin")
        self.assertEqual(reopened["subject"], "Synthetic Bell")


class CheckinTimelineTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def test_outside_photo_history_dates_repeats_and_edits(self):
        from unittest.mock import patch

        add(self.c, key="omit-key", venue="omit-venue", name="Straße", when="2010-12-31 22:30:00")
        add(self.c, key="two", venue="omit-venue", name="Updated", when="2012-04-29 12:00:00")
        add(self.c, key="three", venue="other", name="Updated", when="2012-04-29 12:00:00")
        add(self.c, key="three", venue="other", name="New label", when="2012-04-29 12:00:00")
        with self.c:
            foursquare._store(self.c, [foursquare._record({"id": "missing", "createdAt": 0})], 1)
        data = checkins.timeline(self.c, {})
        self.assertEqual((data["years"], data["total"]), (["2012", "2011", "1970"], 4))
        self.assertNotIn("omit-", str(data))
        unknown = data["items"][-1]
        self.assertIsNone(unknown["name"])
        self.assertIsNone(unknown["offset_min"])
        self.assertIsNone(unknown["at_venue"])
        first = checkins.timeline(self.c, {"year": ["2011"], "q": ["strasse"]})["items"][0]
        self.assertEqual(first["time"], "2011-01-01 07:30:00")
        self.assertEqual(first["at_venue"], 2)
        self.assertIsNone(first["visit_id"])
        self.assertEqual(checkins.timeline(self.c, {"q": ["2012-04"]})["total"], 2)
        with patch.object(checkins, "PAGE_SIZE", 1):
            q = {"venue_at": [str(first["id"])]}
            page = checkins.timeline(self.c, q)
            self.assertEqual((page["next"], page["items"][0]["name"]), (1, "Updated"))
            page = checkins.timeline(self.c, {**q, "offset": ["1"]})
            self.assertEqual((page["previous"], page["next"], page["items"][0]), (0, None, first))

    def test_older_name_search_is_scoped_to_one_observation(self):
        c = self.c
        add(c, name="Current Grill", venue="current-secret")
        add(c, key="second", name="Current Grill", venue="current-secret", when="2011-01-01 08:00:00")
        old = {"id": "one", "createdAt": 1, "venue": {"id": "old-secret", "name": "Straße Tea"}}
        with c:
            foursquare._store(c, [foursquare._record(old)], 1, archive=True, historical=True)
        page = checkins.timeline(c, {"q": ["STRASSE"]})
        item, = page["items"]
        self.assertEqual((item["name"], item["at_venue"], item["time"]), ("Current Grill", 2, "2025-11-24 11:30:00"))
        self.assertEqual(item["earlier_names"], [{"name": "Straße Tea", "different_id": True}])
        self.assertNotIn("secret", str(page))
        self.assertEqual(checkins.timeline(c, {"year": ["1970"], "q": ["Straße"]})["total"], 0)
        answer = checkins.answer(c, "When did I check in at Straße Tea?")
        self.assertEqual(answer["evidence"]["checkins"], [item["id"]])
        self.assertIn("Current Grill", answer["answer"])
        self.assertIn("earlier record Straße Tea", answer["answer"])

    def test_rejections_hide_links_not_observations(self):
        from crumbs import reconcile, review

        add(self.c, name="Synthetic Bell")
        reconcile.reconcile_all(self.c)
        self.assertEqual(checkins.timeline(self.c, {})["items"][0]["visit_id"], 1)
        self.assertEqual(checkins.timeline(self.c, {"photos": ["linked"]})["total"], 1)
        self.assertEqual(checkins.timeline(self.c, {"view": ["venues"]})["items"][0]["linked"], 1)
        self.assertEqual(checkins.timeline(self.c, {"photos": ["unlinked"]})["total"], 0)
        q = self.c.execute("SELECT id FROM review_questions WHERE kind='checkin'").fetchone()[0]
        review.answer_question(self.c, q, "reject")
        self.assertIsNone(checkins.timeline(self.c, {})["items"][0]["visit_id"])
        self.assertEqual(checkins.timeline(self.c, {"photos": ["linked"]})["total"], 0)
        self.assertEqual(checkins.timeline(self.c, {"view": ["venues"]})["items"][0]["linked"], 0)
        self.assertEqual(checkins.timeline(self.c, {"photos": ["unlinked"]})["total"], 1)
        self.assertEqual(checkins.timeline(self.c, {"photos": ["same-day"]})["total"], 1)

    def test_photo_dates_include_folder_days_and_utc_fallback_without_creating_links(self):
        from unittest.mock import patch

        c = self.c
        add(c, "early", when="2024-12-31 18:00:00")
        add(c, "later", when="2025-11-24 08:00:00")
        add(c, "old", when="2024-12-31 12:00:00")
        with c:
            c.execute("""UPDATE media_items SET captured_local='2025-01-01',captured_precision='day',
                         captured_at_source='path-date',captured_offset_min=NULL WHERE id=3""")
            foursquare._store(c, [foursquare._record({"id": "missing", "createdAt": utc_ms("2025-01-01 23:45:00") // 1000})], 1)
        self.assertEqual(checkins.timeline(c, {"photos": ["no-photos"]})["total"], 1)
        self.assertEqual(checkins.timeline(c, {"photos": ["unlinked"]})["total"], 4)
        params = {"photos": ["same-day"], "month": ["01"], "year": ["2025"]}
        with patch.object(checkins, "PAGE_SIZE", 1):
            page = checkins.timeline(c, params)
            self.assertEqual((page["total"], page["next"]), (2, 1))
            self.assertIsNone(page["items"][0]["offset_min"])
            item, = checkins.timeline(c, {**params, "offset": ["1"]})["items"]
            self.assertEqual(item["time"], "2025-01-01 03:00:00")
            self.assertEqual(item["at_venue"], 3)
            self.assertIsNone(item["visit_id"])

    def test_local_photo_questions_and_combined_filters(self):
        from unittest.mock import Mock
        from crumbs import agent, reconcile

        add(self.c)
        add(self.c, "two", when="2025-11-24 09:30:00")
        add(self.c, "three", when="2012-01-02 12:00:00")
        reconcile.reconcile_all(self.c)
        chat = Mock(side_effect=AssertionError("remote question"))
        for clause, value, ids in (
            ("with linked photos", "linked", [1]),
            ("without photo links", "unlinked", [2, 3]),
            ("on days with photos but no link", "same-day", [2]),
            ("on days without photos at Synthetic BBQ in January 2012", "no-photos", [3]),
        ):
            with self.subTest(clause):
                out = agent.run_agent(self.c, "Show check-ins " + clause + "?", chat=chat)
                self.assertEqual(out["checkin_filters"]["photos"], value)
                self.assertEqual(out["evidence"]["checkins"], ids)
                self.assertIn(checkins.PHOTO_FILTERS[value], out["answer"])
        chat.assert_not_called()

    def test_venue_ranking_counts_current_records_and_distinct_dates_after_filtering(self):
        from unittest.mock import patch

        c = self.c
        add(c, "one", venue="private-a", name="Old", when="2024-12-31 18:30:00")
        add(c, "one", venue="private-a", name="First", when="2024-12-31 18:30:00")
        add(c, "two", venue="private-a", name="Common", when="2025-01-01 18:00:00")
        for i in range(3):
            add(c, f"other{i}", venue="private-b", name="Common", when=f"2025-01-02 01:00:0{i}")
        with c:
            foursquare._store(c, [foursquare._record({"id": "missing", "createdAt": 0}),
                                   foursquare._record({"id": "utc", "createdAt": 0,
                                                       "venue": {"id": "private-c"}})], 1)
        q = {"view": ["venues"]}
        page = checkins.timeline(c, q)
        self.assertNotIn("private-", str(page))
        self.assertEqual((page["matching_checkins"], page["without_venue_id"], page["total"]), (7, 1, 3))
        most, repeat, utc = page["items"]
        self.assertEqual((most["count"], most["dates"], most["name"]), (3, 1, "Common"))
        self.assertEqual((repeat["count"], repeat["dates"], repeat["name"]), (2, 2, "Common"))
        self.assertEqual((repeat["first_day"], repeat["last_day"]), ("2025-01-01", "2025-01-02"))
        self.assertEqual((utc["utc_fallbacks"], utc["first_day"]), (1, "1970-01-01"))
        self.assertEqual(checkins.timeline(c, {"view": ["returns"]})["items"], [repeat])
        self.assertEqual(checkins.timeline(c, {"view": ["returns"], "q": ["Common"]})["total"], 0)
        self.assertEqual(checkins.timeline(c, {**q, "q": ["Old"]})["items"][0]["name"], "First")
        self.assertEqual(checkins.timeline(c, {"venue_at": [str(repeat["id"])]})["total"], 2)
        with patch.object(checkins, "PAGE_SIZE", 1):
            page = checkins.timeline(c, {**q, "offset": ["1"]})
            self.assertEqual((page["previous"], page["next"], page["items"]), (0, 2, [repeat]))

    def test_local_most_visited_question_ranks_within_scope_and_keeps_unknown(self):
        from unittest.mock import Mock
        from crumbs import agent

        add(self.c, "old", when="2012-01-01 09:00:00")
        add(self.c, "later", when="2012-01-03 09:00:00")
        add(self.c, "another", venue="b", when="2012-01-04 09:00:00")
        chat = Mock(side_effect=AssertionError("must stay local"))
        out = agent.run_agent(self.c, "Where did I check in most often in Kyoto in 2012?", chat=chat)
        self.assertEqual(out["checkin_filters"], {"view": "venues", "area": "Kyoto", "year": "2012"})
        self.assertEqual(out["evidence"]["checkins"], [2, 3])
        self.assertIn("2 check-ins on 2 dates", out["answer"])
        out = agent.run_agent(self.c, "Check-ins by venue on days without photos", chat=chat)
        self.assertEqual(out["checkin_filters"], {"view": "venues", "photos": "no-photos"})
        out = agent.run_agent(self.c, "Where did I check in on multiple dates?", chat=chat)
        self.assertEqual(out["checkin_filters"], {"view": "returns"})
        self.assertEqual(out["evidence"]["checkins"], [2])
        self.assertEqual(checkins.answer(self.c, "Check-ins on multiple days in 2020")["status"], "unknown")
        chat.assert_not_called()

    def test_validates_filters(self):
        for bad in ({"year": ["20"]}, {"q": ["x" * 201]}, {"offset": ["-2"]}, {"year": ["2019", "2021"]},
                    {"venue_at": ["0"]}, {"provider": ["other"]}, {"photos": ["unknown"]},
                    {"photos": ["linked", "unlinked"]}, {"view": ["bad"]}, {"view": ["venues", "returns"]}):
            with self.assertRaises(ValueError):
                checkins.timeline(self.c, bad)


class OwnerQuestions(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        add(self.c, key="omit-source", venue="omit-identity", name="Straße", when="2010-12-31 22:30:00")
        add(self.c, key="two", name="Straße", when="2015-04-29 12:00:00")
        with self.c:
            foursquare._store(self.c, [foursquare._record({"id": "missing", "createdAt": 0})], 1)

    def test_non_photo_year_uses_local_date_and_never_calls_a_model(self):
        from crumbs import ask, agent
        from unittest.mock import Mock

        question = "When did I check in at STRASSE in 京都 in January 2011?"
        result = ask.ask(self.c, question)
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["evidence"]["visits"], [])
        self.assertEqual(result["evidence"]["checkins"], [1])
        self.assertIn("2011-01-01 07:30 UTC+09:00", result["answer"])
        self.assertNotIn("omit-", str(result))
        chat = Mock(side_effect=AssertionError("must not call"))
        response = agent.run_agent(self.c, question, chat=chat)
        self.assertFalse(response["agent"]["used"])
        self.assertEqual(result["checkins"], response["checkins"])
        chat.assert_not_called()
        self.assertIsNone(checkins.answer(self.c, "What did I eat at a restaurant?"))

    def test_first_latest_unknown_area_and_missing_offset(self):
        earliest = checkins.answer(self.c, "Where was my first check-in?")
        self.assertIn("UTC (local offset unknown)", earliest["answer"])
        self.assertIn("Unknown venue", earliest["answer"])
        last = checkins.answer(self.c, "When was my most recent Foursquare check-in at Straße?")
        self.assertIn("2015-04-29", last["answer"])
        self.assertIn("2 matching", last["answer"])
        self.assertEqual(len(last["checkins"]), 1)
        self.assertEqual(checkins.answer(self.c, "My check-ins in Taiwan")["status"], "unknown")
        self.assertEqual(checkins.answer(self.c, "Show checkins in 2010")["status"], "unknown")
        self.assertEqual(len(checkins.answer(self.c, "How many times have I checked in in Japan?")["checkins"]), 2)
        for value in ("1", "00", "13"):
            with self.assertRaises(ValueError):
                checkins.timeline(self.c, {"month": [value]})
