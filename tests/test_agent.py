"""Glimmer agent loop with a scripted fake model over the synthetic store."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from crumbs import db
from synth import finish_photos
from crumbs.agent import MAX_CALLS, Tools, run_agent
from test_ask_review import build_store


def call(tool, **args):
    return {"id": f"call-{tool}", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}


class FakeGlimmer:
    """Returns scripted messages in order and records what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []

    def __call__(self, messages, tools, tool_choice="auto", timeout=180):
        self.sent.append({"messages": json.loads(json.dumps(messages)), "tool_choice": tool_choice,
                          "tools": [t["function"]["name"] for t in tools]})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class AgentTests(unittest.TestCase):
    def test_uncertain_readings_reach_tools_and_read_only_results_without_raw_data(self):
        from crumbs import ask
        from crumbs.api.contract import agent_output

        with self.conn:
            self.conn.execute("UPDATE extractions SET data_json=json_set(data_json,'$.cannot_determine',json('true'),"
                              "'$.visible_text',?) WHERE media_id=2", ("MATCHA HOUSE\nHidden second line",))
        tools = Tools(self.conn)
        for item in (tools.find_photos(text="MATCHA HOUSE")["photos"][0],
                     tools.day_timeline(date="2025-11-25")["moments"][0],
                     tools.search_dishes(terms="parfait")["visits"][0],
                     tools.visits_at_place(name="Synthetic Tea")["visits"][0], tools.visit_details(2)):
            self.assertIs(item["uncertain_reading"], True)
        self.assertNotIn("uncertain_reading", tools.visit_details(1))
        fake = FakeGlimmer({"tool_calls": [call("find_photos", text="MATCHA HOUSE")]},
                           {"content": "The reading is uncertain [p2]."})
        result = run_agent(self.conn, "Where was the tea?", owner=False, chat=fake)
        direct = ask.ask(self.conn, "Where did I have parfait?")
        self.assertIn("uncertain", direct["answer"])
        for out in (result, direct):
            public = agent_output(out)
            self.assertIs(public["results"][0]["uncertain_reading"], True)
            self.assertNotIn("cannot_determine", json.dumps(public))
            self.assertNotIn("Hidden second line", json.dumps(public))

    def test_read_only_python_caller_cannot_use_private_history_or_send_it_to_the_model(self):
        fake = FakeGlimmer()
        with patch("crumbs.agent.owner_questions.answer") as lookup:
            for question in ("My hotel bookings", "My flights", "My stays", "My trips", "My check-ins",
                             "My saved places", "My shortlist", "Which venues did I like?"):
                result = run_agent(self.conn, question, owner=False, chat=fake)
                self.assertEqual(result["answer"], "Owner access required.")
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(result["results"], [])
                self.assertFalse(any(result["evidence"].values()))
                self.assertFalse(result["agent"]["used"])
            lookup.assert_not_called()
        self.assertFalse(fake.sent)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.temp.name) / "crumbs.db")
        db.init_schema(self.conn)
        build_store(self.conn)

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def test_tool_call_then_cited_answer(self):
        fake = FakeGlimmer({"content": "", "tool_calls": [call("search_dishes", terms="soup dumpling", city="Taipei")]},
                           {"content": "You had soup dumplings on 2026-01-20 at an unnamed place [v3]."})
        r = run_agent(self.conn, "where did I have soup dumplings in Taipei?", chat=fake)
        self.assertEqual(r["status"], "answered")
        self.assertEqual([c["visit_id"] for c in r["results"]], [3])
        self.assertEqual(r["agent"]["grounding"], {"cited": [3], "cited_photos": [], "unsupported_removed": [],
                                                   "unsupported_photos_removed": []})
        tool_msg = fake.sent[1]["messages"][-1]
        self.assertEqual(tool_msg["role"], "tool")
        self.assertEqual(json.loads(tool_msg["content"])["visits"][0]["visit_id"], 3)
        self.assertNotIn("visits_near_me", fake.sent[0]["tools"])  # no location, no location tool

    def test_incomplete_answer_keeps_cards_but_hides_cited_prefix(self):
        plan = {"finish_reason": "tool_calls", "message": {"tool_calls": [call("visit_details", visit_id=1)]}}
        for reason, text in (("length", "Unfinished [v1]"), ("error", "Failed [v1]"),
                             ("content_filter", "Filtered [v1]"), ("stop", "<think>Unfinished [v1]")):
            reply = {"finish_reason": reason, "message": {"content": text}}
            with self.subTest(reason=reason), patch("crumbs.agent.model_endpoints.chat", side_effect=[
                {"choices": [plan]}, {"choices": [reply]}
            ]) as send:
                result = run_agent(self.conn, "What was the grilled fish?")
                self.assertEqual(result["status"], "unknown")
                self.assertNotIn(text, json.dumps(result))
                self.assertEqual(result["evidence"]["visits"], [1])
                self.assertEqual(send.call_count, 2)

    def test_truncated_plan_does_not_execute_even_a_valid_call(self):
        plan = {"finish_reason": "length", "message": {"tool_calls": [call("visit_details", visit_id=2)]}}
        with patch("crumbs.agent.model_endpoints.chat", return_value={"choices": [plan]}) as send, \
                patch.object(Tools, "visit_details") as lookup:
            result = run_agent(self.conn, "Where did I see dumplings?")
        self.assertFalse(result["agent"]["used"])
        lookup.assert_not_called()
        self.assertEqual(send.call_count, 1)

    def test_uncited_or_invented_visits_are_removed(self):
        fake = FakeGlimmer({"content": "", "tool_calls": [call("food_visits_in_city", city="Kyoto")]},
                           {"content": "You ate grilled fish [v1] and also at a famous place [v999]."})
        r = run_agent(self.conn, "what did I eat in Kyoto?", chat=fake)
        self.assertEqual(r["agent"]["grounding"]["unsupported_removed"], [999])
        self.assertNotIn("[v999]", r["answer"])
        self.assertNotIn("famous place", r["answer"])
        self.assertEqual(r["status"], "unknown")
        self.assertEqual([c["visit_id"] for c in r["results"]], [1])

    def test_no_evidence_never_repeats_model_claims(self):
        for text in ("Invented Place", "Invented Place [v1]", "Invented Place [p" + "1" * 5000 + "]"):
            r = run_agent(self.conn, "where?", chat=FakeGlimmer({"content": text}))
            self.assertEqual(r["status"], "unknown")
            self.assertNotIn("Invented", r["answer"])
            self.assertFalse(r["results"])

    def test_records_without_citations_are_offered_separately(self):
        for suffix in ("", "[p1]", "[v1] [v-2]", "[v1] [v" + "1" * 5000 + "]"):
            fake = FakeGlimmer({"tool_calls": [call("search_dishes", terms="grilled fish")]},
                               {"content": "Invented Place " + suffix})
            r = run_agent(self.conn, "fish?", chat=fake)
            self.assertEqual(r["status"], "unknown")
            self.assertNotIn("Invented", r["answer"])
            self.assertEqual(r["evidence"]["visits"], [1])

    def test_references_are_limited_to_displayed_cards(self):
        from unittest.mock import patch

        fake = FakeGlimmer({"tool_calls": [call("visit_details", visit_id=1), call("visit_details", visit_id=2)]},
                           {"content": "A claim with hidden evidence [v1] [v2]"})
        with patch("crumbs.agent.MAX_CARDS", 1):
            result = run_agent(self.conn, "what did I see?", chat=fake)
        self.assertEqual(result["status"], "unknown")
        self.assertNotIn("hidden evidence", result["answer"])
        self.assertEqual(result["evidence"]["visits"], [1])

    def test_no_tool_results_is_unknown(self):
        fake = FakeGlimmer({"content": "", "tool_calls": [call("search_dishes", terms="croissant")]},
                           {"content": "Your history has no record of croissants."})
        r = run_agent(self.conn, "where did I have croissants?", chat=fake)
        self.assertEqual(r["status"], "unknown")
        self.assertEqual(r["results"], [])

    def test_unknown_city_tool_error_reaches_the_model(self):
        fake = FakeGlimmer({"content": "", "tool_calls": [call("food_visits_in_city", city="Synthville")]},
                           {"content": "No record."})
        run_agent(self.conn, "what did I eat in Synthville?", chat=fake)
        self.assertIn("cannot resolve", json.loads(fake.sent[1]["messages"][-1]["content"])["error"])

    def test_place_lookup_uses_registry_then_photo_text(self):
        fake = FakeGlimmer({"content": "", "tool_calls": [call("visits_at_place", name="Synthetic Tea")]},
                           {"content": "Photo text reads Synthetic Tea [v2]."})
        r = run_agent(self.conn, "what did I have at Synthetic Tea?", chat=fake)
        self.assertEqual([c["visit_id"] for c in r["results"]], [2])
        self.assertIn("unverified", json.loads(fake.sent[1]["messages"][-1]["content"])["note"])

    def test_retry_on_server_error_and_empty_answer(self):
        err = urllib.error.HTTPError("http://synthetic", 500, "synthetic", {}, None)
        fake = FakeGlimmer(err, {"content": "", "tool_calls": [call("search_dishes", terms="grilled fish")]},
                           {"content": ""}, {"content": "Grilled fish on 2025-11-24 [v1]."})
        r = run_agent(self.conn, "grilled fish?", chat=fake)
        self.assertEqual(r["answer"], "Grilled fish on 2025-11-24 [v1].")
        self.assertEqual(fake.sent[-1]["tool_choice"], "none")
        self.assertEqual(fake.sent[-1]["tools"], [])  # answer-only turns offer no tools (llama.cpp 500s otherwise)

    def test_offline_glimmer_falls_back_to_parser(self):
        fake = FakeGlimmer(urllib.error.URLError("synthetic connection refused"))
        r = run_agent(self.conn, "where did I have grilled fish?", chat=fake)
        self.assertFalse(r["agent"]["used"])
        self.assertIn("deterministic parser", r["agent"]["error"])
        self.assertEqual([c["visit_id"] for c in r["results"]], [1])

    def test_no_extra_retry_after_provider_or_auth_failures(self):
        for status in (400, 401, 403, 429, 500, 502, 503, 504):
            with self.subTest(status=status), patch("crumbs.agent.model_endpoints.endpoint") as endpoint:
                endpoint.return_value.local = status != 500
                fake = FakeGlimmer(urllib.error.HTTPError("http://synthetic", status, "private", {}, None))
                result = run_agent(self.conn, "grilled fish?", chat=fake)
                self.assertEqual(len(fake.sent), 1)
                self.assertFalse(result["agent"]["used"])
                self.assertNotIn("private", result["agent"]["error"])

    def test_malformed_batches_do_not_default_to_location_lookups(self):
        near = call("visits_near_me")
        bad = {"function": {"name": "visits_near_me", "arguments": "{bad json"}}
        for msg in (None, {"content": [{}]}, {"tool_calls": {}}, {"tool_calls": [None]},
                    {"tool_calls": [near, bad]}, {"tool_calls": [near] * (MAX_CALLS + 1)}):
            with self.subTest(msg=msg), patch.object(Tools, "visits_near_me") as lookup:
                result = run_agent(self.conn, "grilled fish?", 0, 0, chat=FakeGlimmer(msg))
                self.assertFalse(result["agent"]["used"])
                lookup.assert_not_called()

    def test_call_budget_spans_rounds_and_accepts_object_arguments(self):
        details = {"function": {"name": "visit_details", "arguments": {"visit_id": 1}}}
        fake = FakeGlimmer({"tool_calls": [details] * (MAX_CALLS - 1)}, {"tool_calls": [details]},
                           {"content": "Grilled fish [v1]"})
        result = run_agent(self.conn, "grilled fish?", chat=fake)
        self.assertEqual(result["status"], "answered")
        self.assertEqual(fake.sent[-1]["tools"], [])
        self.assertEqual(sum(t["step"] == "tool" for t in result["agent"]["trace"]), MAX_CALLS)
        self.assertEqual(fake.sent[1]["messages"][2]["tool_calls"][0]["function"]["arguments"], '{"visit_id": 1}')

    def test_wrong_argument_types_and_out_of_range_ids_do_not_query(self):
        tools = Tools(self.conn)
        for name, args in (("visit_details", {"visit_id": 2**63}), ("visit_details", {"visit_id": True}),
                           ("search_dishes", {"terms": ["anything"]}), ("find_photos", {"text": 42}),
                           ("visits_at_place", {"name": {}}), ("visits_near_me", {}),
                           ("visits_at_place", {"name": "a" * 513}), ("visit_details", [])):
            self.assertIn("error", tools.call(name, args))

    def test_tools_found_cards_survive_a_mid_loop_failure(self):
        err = urllib.error.URLError("synthetic drop")
        fake = FakeGlimmer({"content": "", "tool_calls": [call("search_dishes", terms="matcha")]}, err)
        r = run_agent(self.conn, "matcha?", chat=fake)
        self.assertTrue(r["agent"]["used"])
        self.assertIn("did not finish", r["answer"])
        self.assertEqual([c["visit_id"] for c in r["results"]], [2])


def add_synthetic_day(c):
    """Visit 4: one synthetic Kyoto day with an anchor, a lunch, and a dessert stop."""
    c.execute("INSERT INTO visits (id,started_at,ended_at,center_lat,center_lon,photo_count,created_by) "
              "VALUES (4,'2025-11-26 10:00:00','2025-11-26 16:45:00',35.0116,135.7681,5,'synthetic')")
    photos = [  # id, time, food, data
        (41, "10:00", False, {"visible_text": "SYNTHETIC GARDEN admission", "place_name_candidates": [{"name": "Synthetic-Garden"}]}),
        (42, "12:46", False, {"visible_text": "SYNTH EEL", "place_name_candidates": [{"name": "SYNTH EEL"}]}),
        (43, "13:02", True, {"dish_candidates": [{"name": "grilled eel rice bowl", "basis": "seen"}]}),
        (44, "16:40", True, {"dish_candidates": [{"name": "shaved ice", "basis": "seen"}]}),
        (45, "16:41", True, {}),
    ]
    for mid, hm, food, data in photos:
        c.execute("INSERT INTO media_items (id,content_hash,source_path,rel_path,captured_at,import_id) "
                  "VALUES (?,?,'synthetic','synthetic.jpg',?,1)", (mid, f"hash{mid}", f"2025-11-26 {hm}:00"))
        c.execute("INSERT INTO visit_media VALUES (4,?)", (mid,))
        c.execute("INSERT INTO classifications (media_id,model,checkpoint,labels_json) VALUES (?,'muse-glimmer-30b','synthetic',?)",
                  (mid, json.dumps({"category": "food" if food else "other"})))
        if data:
            c.execute("INSERT INTO extractions (media_id,model,checkpoint,data_json) VALUES (?,'muse-glimmer-30b','synthetic',?)",
                      (mid, json.dumps(data)))
    finish_photos(c, 540)
    c.commit()


class AnchoredRecallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.temp.name) / "crumbs.db")
        db.init_schema(self.conn)
        build_store(self.conn)
        add_synthetic_day(self.conn)

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def test_anchor_then_day_then_meal_moment(self):
        fake = FakeGlimmer({"content": "", "tool_calls": [call("find_photos", text="Synthetic Garden")]},
                           {"content": "", "tool_calls": [call("day_timeline", date="2025-11-26")]},
                           {"content": "That lunch was where the photo text reads SYNTH EEL [p43] [p99999]."})
        r = run_agent(self.conn, "the eel place the day I went to the synthetic garden?", chat=fake)
        anchor = json.loads(fake.sent[1]["messages"][-1]["content"])
        self.assertEqual(anchor["photos"][0]["photo_id"], 41)  # 'Synthetic Garden' matches 'Synthetic-Garden'
        timeline = json.loads(fake.sent[2]["messages"][-1]["content"])["moments"]
        self.assertEqual([m["time"] for m in timeline], ["10:00-10:00", "12:46-13:02", "16:40-16:41"])
        self.assertEqual(timeline[1]["photo_id"], 43)
        self.assertEqual(timeline[1]["text_photo_ids"], [42])  # the sign, offered for a closer look
        self.assertEqual(r["agent"]["grounding"]["unsupported_photos_removed"], [99999])
        self.assertNotIn("[p99999]", r["answer"])
        self.assertNotIn("SYNTH EEL", r["answer"])
        card = r["results"][0]
        self.assertEqual((card["moment"], card["text_names"], card["media"][0]), ("12:46–13:02", ["SYNTH EEL"], 43))
        self.assertIsNone(card["place"]["name"])  # a photo-text name is never promoted to a verified place
        self.assertIn("recall a meal", fake.sent[0]["messages"][0]["content"])  # the skill is in the prompt

    def test_day_results_authorize_only_the_photo_ids_in_the_visible_moments(self):
        fake = FakeGlimmer({"tool_calls": [call("day_timeline", date="2025-11-26")]},
                           {"content": "Invented visit [v4] [p44]"})
        with patch("crumbs.agent.MAX_MOMENTS", 1):
            result = run_agent(self.conn, "what happened?", chat=fake)
        self.assertEqual(result["status"], "unknown")
        self.assertNotIn("Invented", result["answer"])
        self.assertEqual(result["agent"]["grounding"]["unsupported_removed"], [4])
        self.assertEqual(result["agent"]["grounding"]["unsupported_photos_removed"], [44])
        self.assertEqual([c["photo_id"] for c in result["results"]], [41])

    def test_photo_lookup_can_also_cite_its_visible_visit_id(self):
        fake = FakeGlimmer({"tool_calls": [call("find_photos", text="Synthetic Garden")]},
                           {"content": "Photo text reads Synthetic Garden [v4]."})
        result = run_agent(self.conn, "what did I see?", chat=fake)
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["results"][0]["media"][0], 41)

    def test_look_at_photos_only_for_returned_photos(self):
        looked = []

        def vision(conn, media_id, question):
            looked.append(media_id)
            return "a bowl of shaved ice"
        fake = FakeGlimmer({"content": "", "tool_calls": [call("look_at_photos", photo_ids=[44], question="ice?")]},
                           {"content": "", "tool_calls": [call("day_timeline", date="2025-11-26")]},
                           {"content": "", "tool_calls": [call("look_at_photos", photo_ids=[44], question="ice?")]},
                           {"content": "Shaved ice [p44]."})
        r = run_agent(self.conn, "the shaved ice that day?", chat=fake, vision=vision)
        self.assertIn("only photo_id or text_photo_ids", json.loads(fake.sent[1]["messages"][-1]["content"])["error"])
        self.assertEqual(looked, [44])
        self.assertIn({"step": "look", "seen": ["a bowl of shaved ice"]}, r["agent"]["trace"])
        self.assertEqual(r["results"][0]["photo_id"], 44)

    def test_name_check_looks_at_the_sign_photo_itself(self):
        looked = []

        def vision(conn, media_id, question):
            looked.append(media_id)
            return "SYNTH EEL HOUSE"
        fake = FakeGlimmer({"content": "", "tool_calls": [call("day_timeline", date="2025-11-26")]},
                           {"content": "", "tool_calls": [call("look_at_photos", photo_ids=[42], question="name?")]},
                           {"content": "A closer look reads SYNTH EEL HOUSE [p42]."})
        r = run_agent(self.conn, "the eel place that day?", chat=fake, vision=vision)
        self.assertEqual(looked, [42])  # the text photo, not the moment's food photo
        self.assertEqual(fake.sent[-1]["tools"], [])  # after a look, the next turn only answers
        self.assertEqual(r["results"][0]["moment"], "12:46–13:02")

    def test_failed_look_has_no_observation_or_name_instruction(self):
        for seen in (None, " ", "<think>incomplete"):
            fake = FakeGlimmer({"tool_calls": [call("day_timeline", date="2025-11-26")]},
                               {"tool_calls": [call("look_at_photos", photo_ids=[42], question="sign?")]},
                               {"content": "The stored text mentions eel [p42]."})
            with self.subTest(seen=seen):
                run_agent(self.conn, "the eel place that day?", chat=fake, vision=lambda *_, seen=seen: seen)
                result = json.loads(fake.sent[-1]["messages"][-1]["content"])
                self.assertEqual(result["observations"], [])
                self.assertEqual((result["failed"], result["total_found"]), (1, 0))
                self.assertIn("error", result)

    def test_parallel_calls_can_only_read_earlier_replies_and_share_a_budget(self):
        looked = []

        def vision(conn, media_id, question):
            looked.append((media_id, question))
            if media_id == 41:
                raise TimeoutError
            return "photo"

        def look(ids, question="read"):
            return call("look_at_photos", photo_ids=ids, question=question)

        fake = FakeGlimmer({"tool_calls": [call("day_timeline", date="2025-11-26"), look([41], "guessed")]},
                           {"tool_calls": [look([41.0]), look([41, 42, 43, 99]), look([41, 41, 42]), look([41]),
                                           look([43]), look([44])]},
                           {"content": "Grilled eel [p43]"})
        result = run_agent(self.conn, "what happened?", chat=fake, vision=vision)
        self.assertEqual(looked, [(41, "read"), (42, "read"), (43, "read")])
        self.assertNotIn("TimeoutError", json.dumps(fake.sent))
        self.assertIn({"step": "look", "seen": ["photo"]}, result["agent"]["trace"])
        self.assertEqual(result["status"], "answered")
        self.assertEqual(fake.sent[-1]["tools"], [])


if __name__ == "__main__":
    unittest.main()
