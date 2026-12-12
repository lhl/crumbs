"""Owner timelines and their underlying observations, all synthetic."""

import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import checkins, history, pipeline, reconcile, review, signage
from test_checkins import add, fixture


def add_trip(c):
    with c:
        c.execute("INSERT INTO trips(id,name,started_at,ended_at,created_by) "
                  "VALUES (5,'Tea trail','2025-11-24 12:00:00','2025-11-25 13:00:00','synthetic')")
        c.execute("INSERT INTO trip_visits VALUES (5,1),(5,2)")


def uncertain_sign(c):
    c.execute("UPDATE media_items SET gps_lat=35.0116,gps_lon=135.7681 WHERE id=1")
    c.execute("UPDATE extractions SET data_json=json_set(data_json,'$.cannot_determine',json('true')) WHERE media_id=1")
    signage.match_photos(c)
    signage.project_onto_visits(c)


class HistoryTests(TestCase):
    def test_only_active_explicitly_recovered_classifications_are_flagged(self):
        c = self.c

        def photo():
            return history.read(c, {"visit": ["1"]})["stops"][0]["evidence"]["photos"][0]

        with c:
            c.execute("UPDATE classifications SET raw_json=? WHERE media_id=1",
                      (json.dumps({"recovered": True, "content_text": "omit private reply"}),))
            c.execute("UPDATE classifications SET raw_json=? WHERE media_id=2", (json.dumps({"recovered": 1}),))
            c.execute("UPDATE classifications SET raw_json='invalid' WHERE media_id=3")
        self.assertEqual(pipeline.status(c)["counts"]["recovered_classifications"], 1)
        self.assertTrue(photo()["classification_recovered"])
        self.assertNotIn("classification_confidence", photo())
        self.assertNotIn("omit private reply", json.dumps(photo()))
        with c:
            c.execute("INSERT INTO classifications(media_id,model,checkpoint,labels_json) "
                      "SELECT media_id,model,'new',json_set(labels_json,'$.confidence','medium') "
                      "FROM classifications WHERE media_id=1")
            c.execute("INSERT INTO classifications(media_id,model,checkpoint,labels_json,raw_json,role) "
                      "SELECT media_id,model,'alternative',labels_json,raw_json,'comparator' "
                      "FROM classifications WHERE media_id=1 AND checkpoint='synthetic'")
        self.assertEqual(pipeline.status(c)["counts"]["recovered_classifications"], 0)
        self.assertNotIn("classification_recovered", photo())
        self.assertEqual(photo()["classification_confidence"], "medium")

    def test_selected_classification_visible_with_its_batch(self):
        from crumbs import classify

        with self.c:
            self.c.execute("""UPDATE classifications SET raw_json='{"recovered":true}' WHERE media_id=1""")
        result = {"parsed": {"category": "food", "evidence_types": ["dish"], "confidence": "medium"},
                  "raw": {}, "created_by": "test-selected"}
        with patch.object(classify, "classify_one", return_value=result):
            self.assertEqual(classify.classify_selected(self.c, ["1"])["classified"], 1)
        photo = history.read(self.c, {"visit": ["1"]})["stops"][0]["evidence"]["photos"][0]
        self.assertEqual(photo["classification_stage"], "classify-photos")
        self.assertEqual(photo["classification_method"], "test-selected")
        self.assertIsNotNone(photo["classification_run"])
        self.assertNotIn("classification_recovered", photo)

    def test_review_choices_expire_when_the_uncertainty_warning_changes(self):
        c = self.c
        with c:
            uncertain_sign(c)
            c.execute("UPDATE review_questions SET place_id=NULL,kind='unknown-food' WHERE id=10")
        choice = review.stop_controls(c, 1)["candidates"][0]["choice"]
        with c:
            c.execute("INSERT INTO extractions(media_id,model,checkpoint,data_json) "
                      "SELECT 1,model,'new',json_set(data_json,'$.cannot_determine',json('false')) "
                      "FROM extractions WHERE media_id=1")
            signage.match_photos(c)
            signage.project_onto_visits(c)
        with self.assertRaisesRegex(ValueError, "candidate changed"):
            review.answer_question(c, 10, "select", choice=choice)
        fresh = review.stop_controls(c, 1)["candidates"][0]
        self.assertNotIn("reading_flags", fresh)
        self.assertTrue(review.answer_question(c, 10, "select", choice=fresh["choice"])["ok"])

    def test_uncertain_sign_matches_keep_the_reading_used_for_the_ranking(self):
        c = self.c
        with c:
            uncertain_sign(c)
            c.execute("UPDATE review_questions SET priority=10 WHERE id=10")
        before = c.total_changes
        stop = history.read(c, {"visit": ["1"]})["stops"][0]
        self.assertTrue(stop["evidence"]["photos"][0]["uncertain_reading"])
        flags = {"flagged": 1, "matched": 1}
        self.assertEqual(stop["evidence"]["ranking"][0]["reading_flags"], flags)
        self.assertEqual(stop["place_review"]["candidates"][0]["reading_flags"], flags)
        self.assertEqual(review.inbox(c)["question"]["candidates"][0]["reading_flags"], flags)
        self.assertEqual(c.total_changes, before)
        with c:
            c.execute("UPDATE visit_resolutions SET reasons_json=json_set(reasons_json,'$.ranked[0].why[0]',"
                      "'signage-text name match (+50)') WHERE visit_id=1")
        self.assertEqual(history.ask.visit_place(c, 1)["source"], "uncertain sign text + GPS")
        with c:
            c.execute("UPDATE visit_media SET visit_id=1 WHERE media_id=2")
            c.execute("UPDATE media_items SET gps_lat=35.0116,gps_lon=135.7681 WHERE id=2")
            c.execute("UPDATE extractions SET data_json=json_set(data_json,'$.place_name_candidates[0].name',"
                      "'Synthetic Grill','$.cannot_determine',json('false')) WHERE media_id=2")
            signage.match_photos(c)
            signage.project_onto_visits(c)
            c.execute("INSERT INTO extractions(media_id,model,checkpoint,data_json) "
                      "SELECT 1,model,'new',data_json FROM extractions WHERE media_id=2")
        evidence = history.read(c, {"visit": ["1"]})["stops"][0]["evidence"]
        self.assertNotIn("uncertain_reading", evidence["photos"][0])
        self.assertEqual(evidence["ranking"][0]["reading_flags"], {"flagged": 1, "matched": 2})
        self.assertEqual(history.ask.visit_place(c, 1)["source"], "sign text + GPS")
        with c:
            signage.match_photos(c)
            signage.project_onto_visits(c)
        self.assertEqual(signage.reading_flags(c, 1), {})

    def test_request_a_review_even_when_the_stop_is_outside_the_queue(self):
        c = self.c
        def detail():
            return history.read(c, {"visit": ["3"]})["stops"][0]
        start = detail()["place_review"]["request"]
        self.assertIsNone(detail()["card"]["review"])
        self.assertFalse(c.execute("SELECT 1 FROM corrections").fetchone())
        with self.assertRaises(ValueError):
            review.request_review(c, 1, start["key"])
        question = review.request_review(c, **start)
        with self.assertRaises(ValueError):
            review.request_review(c, **start)
        self.assertEqual(detail()["card"]["review"]["question_id"], question["question_id"])
        review.answer_question(c, question["question_id"], "name", "Fictional cafe")
        self.assertEqual(detail()["card"]["place"]["name"], "Fictional cafe")
        self.assertEqual(review.inbox(c)["calibration"]["answers"], 0)
        self.assertEqual(review.inbox(c)["history"][1]["status"], "requested")
        self.assertIsNone(review.inbox(c)["history"][1]["reopen"])
        review.reopen(c, **detail()["place_review"]["reopen"])
        self.assertIsNone(detail()["card"]["place"]["name"])

    def test_request_bound_to_current_photos_and_direct_owner_reads(self):
        c = self.c
        controls = history.read(c, {"visit": ["1"]})["stops"][0]["place_review"]
        self.assertEqual(controls["candidates"][0]["id"], 1)
        self.assertNotIn("place_review", history.read(c, {"trip": ["5"]})["stops"][0])
        start = review.stop_controls(c, 3)["request"]
        with c:
            c.execute("UPDATE visit_media SET visit_id=3 WHERE media_id=1")
        with self.assertRaises(ValueError):
            review.request_review(c, **start)
        self.assertEqual(c.execute("SELECT count(*) FROM corrections").fetchone()[0], 0)

    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        add_trip(self.c)

    def test_earlier_checkins_only_on_owner_stop(self):
        from crumbs.api import queries

        c = self.c
        c.execute("UPDATE visits SET local_date=substr(started_at,1,10)")
        for i in range(6):
            add(c, f"prior{i}", "Synthetic Prior", "2025-10-12 02:00:00", f"omit-{i}")
        add(c, "sign", "Synthetic Grill", "2025-10-06 16:00:00", "omit-venue", 35.0126)
        add(c, "later", "Different Name", "2025-10-09 02:00:00", "omit-venue")
        add(c, "same", "Contemporaneous", venue="same")
        detail = history.read(c, {"visit": ["1"]})["stops"][0]
        clues = detail["evidence"]["earlier_checkins"]
        self.assertEqual((clues["venues"], len(clues["examples"])), (7, 5))
        self.assertEqual(clues["examples"][0], {"name": "Synthetic Grill", "name_match": True,
                         "distance_m": 111, "day": "2025-10-07", "dates": 2})
        for value in ("omit-", "lat", "checked_utc", "Contemporaneous"):
            self.assertNotIn(value, json.dumps(clues))
        self.assertNotIn("earlier_checkins", json.dumps(history.read(c, {"trip": ["5"]})))
        for response in (detail["card"], queries.visit(c, 1, 1), queries.visit(c, 1, 2)):
            self.assertNotIn("Synthetic Prior", json.dumps(response))

    def test_trip_day_and_evidence(self):
        home = history.read(self.c, {})
        self.assertEqual((len(home["days"]), len(home["places"]), home["unknown_places"]), (3, 1, 2))
        self.assertEqual(home["trips"][0]["count"], 2)
        with patch.object(history, "PAGE_SIZE", 1):
            self.assertEqual(history.read(self.c, {"trip": ["5"]})["next"], 1)
            page = history.read(self.c, {"trip": ["5"], "offset": ["1"]})
            self.assertIsNone(page["next"])
            self.assertEqual(page["stops"][0]["visit_id"], 2)
        stop = history.read(self.c, {"day": ["2025-11-24"]})["stops"][0]
        self.assertEqual(stop["trip"], "Tea trail")
        self.assertEqual(stop["card"]["media"], [1])
        self.assertNotIn("evidence", stop)
        detail = history.read(self.c, {"visit": ["1"]})["stops"][0]["evidence"]
        self.assertEqual(detail["moments"][0]["media"], [1])
        self.assertEqual(detail["photos"][0]["dishes"][0]["name"], "grilled fish")
        self.assertEqual(detail["ranking"][0]["source"], "synthetic")
        self.assertNotIn("source_path", json.dumps(detail))
        self.c.execute("UPDATE visit_resolutions SET status='unknown', top_place_id=NULL, reasons_json='[\"no GPS center\"]'")
        self.assertEqual(history.read(self.c, {"visit": ["1"]})["stops"][0]["evidence"]["notes"], ["no GPS center"])

    def test_directory_clues_are_exact_bounded_and_separate_from_scores(self):
        def stop():
            return history.read(self.c, {"visit": ["1"]})["stops"][0]

        baseline = stop()
        for i, lat in enumerate((0.0012, 0.0011, 0.001, 0.0001, 0.002)):
            self.c.execute("INSERT INTO places(external_id,name,names_json,sector,source,lat,lon) "
                           "VALUES(?,?,?,'shop','synthetic',?,0)",
                           (f"omit-{i}", f"Example Bookstore {i}", '["Synthetic-Grill","Synthetic Grill"]', lat))
        self.assertEqual(stop()["evidence"]["photos"][0]["directory"], [])  # no photo GPS
        self.c.execute("UPDATE media_items SET gps_lat=0,gps_lon=0 WHERE id=1")
        after = stop()
        photo = after["evidence"]["photos"][0]
        clue, = photo["directory"]
        self.assertEqual((clue["total"], clue["read"]), (4, "Synthetic Grill"))
        self.assertEqual([p["name"] for p in clue["listings"]], [f"Example Bookstore {i}" for i in (3, 2, 1)])
        self.assertNotIn("omit-", json.dumps(photo))
        self.assertNotIn("gps_lat", photo)
        self.assertEqual(after["place"], baseline["place"])
        self.assertEqual(after["evidence"]["ranking"], baseline["evidence"]["ranking"])
        self.c.execute("UPDATE places SET names_json='[\"Synthetic Grill House\",\"Museum\",\"10000\"]'")
        self.assertEqual(history.directory_clues(self.c, 0, 0, [{"name": n} for n in
                         ("Synthetic Grill", "MUSEUM", "10000")]), [])

    def test_group_only_by_known_identity_and_respect_owner_decisions(self):
        add(self.c, name="Synthetic Lantern", venue="never-disclose-this-id")
        add(self.c, key="two", name="Synthetic Lantern", venue="never-disclose-this-id", when="2025-11-25 03:30:00")
        reconcile.reconcile_all(self.c)
        idx = history.read(self.c, {})
        self.assertNotIn("never-disclose-this-id", json.dumps(idx))
        item = idx["places"][0]
        self.assertEqual((item["count"], item["confirmed"], item["basis"]), (2, 0, "check-in venue"))
        q = self.c.execute("SELECT id FROM review_questions WHERE kind='checkin' LIMIT 1").fetchone()[0]
        review.answer_question(self.c, q, "confirm")
        self.assertEqual(history.read(self.c, {})["places"][0]["confirmed"], 1)
        self.assertEqual(history.read(self.c, {"place": [item["key"]]})["total"], 2)
        add(self.c, key="two", name="Synthetic Lantern", venue="different", when="2025-11-25 03:30:00")
        checkins.link(self.c)
        self.assertEqual(len(history.read(self.c, {})["places"]), 2)

    def test_rejections_free_labels_and_bad_input(self):
        review.answer_question(self.c, 10, "reject")
        review.answer_question(self.c, 11, "name", "Synthetic Grill")
        idx = history.read(self.c, {})
        self.assertEqual([(p["count"], p["basis"]) for p in idx["places"]], [(1, "same label")])
        with self.assertRaises(ValueError):
            history.read(self.c, {"day": ["2025-11-25"], "visit": ["2"]})
        with self.assertRaises(ValueError):
            history.read(self.c, {"offset": ["-1"]})
        with self.assertRaises(LookupError):
            history.read(self.c, {"visit": ["bad"]})
