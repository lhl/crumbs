"""Constructed lodging evidence with conflicting names and unknown dates."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from crumbs import agent, ask, history, itinerary, lodging
from test_checkins import add, fixture
from test_history import add_trip
from test_itinerary import calendar, event


def add_night(c):
    # Fixture spans the night of the 24th, with an explicitly distant home baseline.
    with c:
        c.execute("UPDATE trips SET started_utc='2025-11-24 03:00:00', ended_utc='2025-11-25 04:00:00'")
        c.execute("""INSERT INTO home_periods(started_on,ended_on,center_lat,center_lon,nights,months_json,created_by)
                     VALUES ('2025-11-01','2025-11-30',1,1,20,'[]','synthetic')""")
        c.execute("""INSERT INTO stays(started_at,ended_at,started_local,ended_local,zone,overnight,
                                      center_lat,center_lon,point_count,created_by)
                     VALUES ('2025-11-24 14:00:00','2025-11-24 22:00:00','2025-11-24 23:00:00','2025-11-25 07:00:00',
                             'Asia/Tokyo',1,35.0116,135.7681,8,'synthetic')""")
        c.execute("""INSERT INTO places(external_id,name,sector,lat,lon,source) VALUES
            ('hotel1','Map Inn','lodging',35.0116,135.7681,'synthetic'),
            ('hotel2','Another Map Inn','lodging',35.0117,135.7681,'synthetic')""")
        c.execute("""UPDATE classifications SET labels_json='{"category":"trip","evidence_types":["lodging"]}'
                     WHERE media_id=2""")
        c.execute("UPDATE media_items SET captured_local='2025-11-25 08:00:00',gps_lat=35.0116,gps_lon=135.7681 WHERE id=2")
    add(c, name="Check-in Inn", when="2025-11-24 12:30:00")
    with c:
        c.execute("UPDATE checkin_observations SET category='Hotel'")
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "generated.ics"
        p.write_text(calendar(
            event("in", "Check-in: Planned Inn", ";VALUE=DATE:20251124", ";VALUE=DATE:20251125",
                  extra="GEO:35.0116;135.7681\n"),
            event("out", "Check-out: Planned Inn", ";VALUE=DATE:20251125", ";VALUE=DATE:20251126",
                  extra="GEO:35.0116;135.7681\n"),
            event("flight", "ZZ000 AAA to BBB", start=":20251124T140000Z", end=":20251124T160000Z")))
        itinerary.import_tripit(c, p)


class LodgingTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        add_trip(self.c)
        add_night(self.c)

    def test_unmerged_sources_and_trip_scope(self):
        page = history.read(self.c, {"trip": ["5"]})
        self.assertEqual(len(page["plans"]), 3)
        self.assertEqual(page["lodging"]["other_checkins"], [])
        night, = page["lodging"]["nights"]
        self.assertEqual(night["night"], "2025-11-24")
        self.assertEqual(night["nearby_count"], 2)
        self.assertEqual(night["checkins"][0]["name"], "Check-in Inn")
        self.assertEqual(night["plans"][0]["name"], "Planned Inn")
        self.assertEqual(night["photos"][0]["media_id"], 2)
        self.assertNotIn("lat", night["plans"][0])
        self.assertNotIn("center_lat", json.dumps(night))
        self.assertNotIn("name", night)
        self.assertEqual(lodging.evidence(self.c, 9)["nights"], [])

    def test_schedule_survives_missing_tracks_and_keeps_gps_evidence_separate(self):
        c = self.c
        first = lodging.overview(c)
        plan, = first["scheduled"]
        self.assertEqual((plan["nights"], plan["name"], plan["overlaps"]), (1, "Planned Inn", 0))
        self.assertEqual(plan["gps_dates"], ["2025-11-24"])
        self.assertEqual(plan["events"], first["nights"][0]["plans"][0]["events"])
        self.assertNotIn("lat", plan)
        self.assertNotIn("lon", plan)
        self.assertIsNone(plan["review"]["decision"])
        self.assertEqual(first["planned_dates"], 1)
        c.execute("DELETE FROM home_periods")
        second = lodging.overview(c)
        self.assertFalse(second["has_home"])
        self.assertEqual(second["nights"], [])
        self.assertEqual(second["scheduled"], [plan | {"gps_dates": []}])
        c.execute("UPDATE itinerary_observations SET status='tentative' WHERE kind='lodging_out'")
        self.assertEqual(lodging.overview(c)["scheduled"], [])

    def test_overlaps_include_all_sources_and_exclude_checkout_date(self):
        c = self.c
        with c:
            batch = c.execute("""INSERT INTO source_imports(kind,scope,source_ref)
                              VALUES ('msgvault','synthetic','synthetic')""").lastrowid
            for k, start, end in ((7, 23, 25), (8, 25, 26), (9, 24, 26)):
                c.execute("""INSERT INTO itinerary_observations
                    (id,provider,event_key,sequence,revised_utc,kind,status,starts_at,ends_at,time_kind,name,import_id)
                    VALUES (?,'msgvault',?,0,'2025-10-01','lodging','confirmed',?,?,'date','Other Inn',?)""",
                          (k, str(k), f"2025-11-{start}", f"2025-11-{end}", batch))
        report = lodging.overview(c)
        self.assertEqual(report["planned_dates"], 3)
        self.assertEqual(sum(p["nights"] for p in report["scheduled"]), 6)
        by_id = {p["events"][0]: p for p in report["scheduled"] if p["provider"] == "msgvault"}
        self.assertEqual({k: p["overlaps"] for k, p in by_id.items()}, {7: 2, 8: 1, 9: 3})
        self.assertTrue(all(p["near"] is None and not p["gps_dates"] for p in by_id.values()))

    def test_multiple_nights_unknown_zones_and_home(self):
        self.c.execute("UPDATE stays SET ended_local='2025-11-26 05:00:00',ended_at='2025-11-25 20:00:00'")
        first, second = lodging.evidence(self.c)["nights"]
        self.assertEqual(first["trip_id"], 5)
        self.assertIsNone(second["trip_id"])
        self.assertEqual(second["plans"], [])
        self.c.execute("UPDATE stays SET zone=NULL")
        out = lodging.evidence(self.c)
        self.assertFalse(out["nights"])
        self.assertEqual(len(out["other_checkins"]), 1)
        self.c.execute("UPDATE stays SET zone='Asia/Tokyo'")
        self.c.execute("UPDATE home_periods SET center_lat=35.0116,center_lon=135.7681")
        self.assertEqual(lodging.evidence(self.c), {"has_home": True, "nights": [], "other_checkins": []})
        self.c.execute("DELETE FROM home_periods")
        self.assertFalse(lodging.evidence(self.c)["has_home"])

    def test_no_hotel_bar_or_unrelated_booking(self):
        self.c.execute("UPDATE checkin_observations SET category='Hotel Bar'")
        self.c.execute("UPDATE itinerary_observations SET lat=1 WHERE kind='lodging_in'")
        out = lodging.evidence(self.c)
        self.assertEqual(out["nights"][0]["checkins"], [])
        self.assertEqual(out["nights"][0]["plans"], [])
        self.assertFalse(out["other_checkins"])

    def test_timed_hotel_pair_and_exclusive_end(self):
        self.c.execute("UPDATE itinerary_observations SET starts_utc='2025-11-23 19:30:00' WHERE kind='lodging_in'")
        with patch("crumbs.tz.zone_at", return_value="Asia/Tokyo"):
            pair, = itinerary.lodging_spans(self.c)
        self.assertEqual(pair["arrival"], "2025-11-24")
        self.c.execute("UPDATE trips SET started_at='2025-11-25 00:00:00',started_utc='2025-11-24 16:00:00'")
        trip = self.c.execute("SELECT * FROM trips").fetchone()
        self.assertFalse(any(itinerary.overlaps(e, trip) for e in itinerary.events(self.c) if e["kind"] == "flight"))

    def test_owner_confirmation_survives_ids_and_never_overwrites_sources(self):
        c = self.c
        night, = lodging.evidence(c)["nights"]
        first = night["review"]
        self.assertIsNone(first["decision"])
        result = lodging.review(c, first["key"], 0, "stay", "  Fictional Cottage ")
        self.assertEqual(result["name"], "Fictional Cottage")
        with c:
            c.execute("UPDATE stays SET id=99")
        confirmed, = history.read(c, {"trip": ["5"]})["lodging"]["nights"]
        self.assertEqual(confirmed["review"], result)
        self.assertEqual(confirmed["stay_id"], 99)
        self.assertEqual(confirmed["checkins"], night["checkins"])
        with self.assertRaises(lodging.StaleNight):
            lodging.review(c, first["key"], 0, "dismiss")
        second = lodging.review(c, first["key"], result["revision"], "dismiss")
        self.assertIsNone(second["name"])
        last = lodging.review(c, first["key"], second["revision"], "clear")
        self.assertEqual(lodging.evidence(c)["nights"][0]["review"], last)
        self.assertEqual(c.execute("SELECT count(*) FROM lodging_reviews").fetchone()[0], 3)
        self.assertEqual(c.execute("SELECT count(*) FROM corrections").fetchone()[0], 0)

    def test_nights_of_same_stay_are_separate_and_changed_location_is_stale(self):
        c = self.c
        with c:
            c.execute("UPDATE stays SET ended_local='2025-11-26 05:00:00',ended_at='2025-11-25 20:00:00'")
        a, b = [n["review"] for n in lodging.evidence(c)["nights"]]
        self.assertNotEqual(a["key"], b["key"])
        saved = lodging.review(c, a["key"], 0, "stay")
        self.assertIsNone(saved["name"])
        self.assertEqual(lodging.evidence(c)["nights"][1]["review"], b)
        with c:
            c.execute("UPDATE stays SET center_lon=12")
        with self.assertRaises(lodging.StaleNight):
            lodging.review(c, a["key"], saved["revision"], "clear")
        self.assertIsNone(lodging.evidence(c)["nights"][0]["review"]["decision"])
        with c:
            c.execute("DELETE FROM home_periods")
        with self.assertRaises(lodging.StaleNight):
            lodging.review(c, b["key"], 0, "dismiss")

    def test_invalid_or_inconsistent_answer(self):
        first = lodging.evidence(self.c)["nights"][0]["review"]
        for decision, name in (("stay", "a" * 251), ("stay", "x\ny"), ("dismiss", "Inn"), ("other", None)):
            with self.assertRaises(ValueError):
                lodging.review(self.c, first["key"], 0, decision, name)
        self.assertFalse(list(self.c.execute("SELECT * FROM lodging_reviews")))

    def test_overnight_answer_locally_distinguishes_plans_and_decisions(self):
        c = self.c
        question = "Where did I stay in Kyoto in November 2025?"
        result = agent.run_agent(c, question, chat=lambda *_a, **_k: self.fail("Model called"))
        self.assertFalse(result["agent"]["used"])
        self.assertEqual(result["status"], "unknown")
        self.assertIn("Plan · Planned Inn", result["answer"])
        self.assertIn("Check-in · Check-in Inn", result["answer"])
        self.assertNotIn("Map Inn", json.dumps(result))
        self.assertNotIn("center_lat", json.dumps(result))
        key, = result["evidence"]["nights"]
        saved = lodging.review(c, key, 0, "stay", "Cloud House")
        for prompt in (question, "My stays in 京都 in 2025", "When did we stay at Cloud House?",
                       "Where was my hotel on 2025-11-24?", "My last confirmed stay in Japan"):
            with self.subTest(prompt=prompt):
                out = ask.ask(c, prompt)
                self.assertIn("You confirmed · Cloud House", out["answer"])
                self.assertNotIn("Planned Inn", out["answer"])
                self.assertEqual(out["status"], "answered")
        for prompt in ("my stays in France", "my stays in April 2025", "my stays on 2025-11-25",
                       "When did I stay at Planned Inn?"):
            self.assertEqual(ask.ask(c, prompt)["lodging"], [])
        lodging.review(c, key, saved["revision"], "dismiss")
        self.assertEqual(ask.ask(c, question)["lodging"], [])

    def test_planned_stays_use_property_dates_without_asserting_attendance(self):
        c = self.c
        c.execute("DELETE FROM home_periods")
        c.execute("UPDATE itinerary_observations SET starts_at='2025-11-27' WHERE kind='lodging_out'")
        for question in ("My planned stays", "Scheduled stays in 京都 in 2025", "My first hotel booking?",
                         "Booked hotels in Japan", "Lodging plans at Planned Inn in November 2025",
                         "Hotel reservations on 2025-11-26", "Planned stays on my last trip"):
            with self.subTest(question):
                out = agent.run_agent(c, question, chat=lambda *_a, **_k: self.fail("Unexpected model call"))
                self.assertFalse(out["agent"]["used"])
                self.assertEqual(out["status"], "answered")
                self.assertIn("Stay unverified", out["answer"])
                row, = out["scheduled"]
                self.assertEqual((row["nights"], row["gps_dates"], row["name"]), (3, [], "Planned Inn"))
                self.assertEqual(out["evidence"]["plans"], [{"provider": "tripit", "id": k} for k in row["events"]])
                self.assertNotIn("lat", row)
                self.assertNotIn("lon", row)
                if "trip" in question:
                    self.assertEqual(out["evidence"]["trips"], [5])
        for question in ("Hotel bookings on 2025-11-27", "Planned stays on 2025-11-23", "Lodging plans in France",
                         "Hotel reservations at Map Inn", "Booked stays in 2020", "Hotel reservations on 2025-02-29"):
            with self.subTest(question):
                out = ask.ask(c, question)
                self.assertEqual((out["status"], out["scheduled"]), ("unknown", []))
        self.assertNotIn("scheduled", ask.ask(c, "When did I stay at Planned Inn?"))

    def test_no_guess_for_unnamed_or_missing_overnights(self):
        c = self.c
        with c:
            c.execute("UPDATE stays SET ended_local='2025-11-26 05:00:00',ended_at='2025-11-25 20:00:00'")
        first = ask.ask(c, "My first stay")["lodging"][0]
        self.assertEqual(first["night"], "2025-11-24")
        self.assertEqual(ask.ask(c, "My last stay")["lodging"][0]["night"], "2025-11-25")
        lodging.review(c, first["key"], 0, "stay")
        answer = ask.ask(c, "Where did I stay?")
        self.assertIn("name unknown", answer["answer"])
        self.assertIsNone(answer["lodging"][0]["name"])
        self.assertIn("1 confirmed · 1 possible", answer["answer"])
        c.execute("DELETE FROM home_periods")
        self.assertIn("home baseline", ask.ask(c, "Where did I stay?")["answer"])

    def test_one_date_with_distinct_confirmations_and_a_rejected_plan_clue(self):
        from crumbs import plan_reviews

        c = self.c
        report = lodging.overview(c)
        plan = report["scheduled"][0]["review"]
        dismissed = plan_reviews.review(c, **(plan | {"decision": "dismiss"}))
        possible = ask.ask(c, "Where did I stay?")
        self.assertIn("Check-in Inn", possible["answer"])
        self.assertNotIn("Planned Inn", possible["answer"])
        plan_reviews.review(c, **(dismissed | {"decision": "stay"}))
        night = report["nights"][0]["review"]
        lodging.review(c, night["key"], night["revision"], "stay", "Cloud House")
        for question in ("Where did I stay?", "My last confirmed stay", "My stays on trip #5"):
            result = ask.ask(c, question)
            self.assertEqual({r["name"] for r in result["lodging"]}, {"Cloud House", "Planned Inn"})
            self.assertIn("1 confirmed · 0 possible", result["answer"])
            self.assertEqual(result["evidence"]["nights"], [night["key"]])
            self.assertEqual(len(result["evidence"]["plans"]), 2)
