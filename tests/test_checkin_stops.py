"""Evidence groups must never create more source records or circular matches."""
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from crumbs import agent, ask, checkins, foursquare, reconcile, review
from test_checkins import add, fixture
from test_foursquare import checkin


def record(n, seconds, venue="omit-venue", *, lat=35, name="Synthetic Tea", offset=345):
    item = checkin(n, name)
    item["createdAt"] += seconds
    item["timeZoneOffset"] = offset
    item["venue"]["id"] = venue
    item["venue"]["location"]["lat"] = lat
    return item


class StandaloneTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def put(self, *rows):
        return foursquare.import_bytes(self.c, json.dumps(rows).encode())

    def page(self, **params):
        page = checkins.owner_timeline(self.c, {"view": ["stops"], **{k: [v] for k, v in params.items()}})
        self.assertNotIn("omit-", str(page))
        self.assertNotIn('"lat"', json.dumps(page))
        counts = page["stop_counts"]
        self.assertEqual(counts["matching_checkins"], sum(counts[k] for k in (
            "included", "linked", "near_photo_stop", "incomplete_venue")))
        key = {"gps": "with_dwell", "repeated": "repeated"}.get(params.get("support"), "stops")
        self.assertEqual(counts[key], page["total"])
        return page

    def test_capped_span_with_newest_first_and_chronological_source_rows(self):
        self.put(record(1, 0), record(2, 2000), record(3, 3600), record(4, 3601))
        with patch.object(checkins, "PAGE_SIZE", 1):
            page = self.page()
            self.assertEqual((page["total"], page["stop_counts"]["repeated"], page["next"]), (2, 1, 1))
            self.assertEqual(page["items"][0]["id"], 4)
            page = self.page(offset="1")
            self.assertEqual((page["next"], page["previous"]), (None, 0))
            group, = page["items"]
            self.assertEqual([r["id"] for r in group["observations"]], [1, 2, 3])
            self.assertEqual(group["observations"][0]["time"], "2025-01-01 05:45:00")
            first = checkins.timeline(self.c, {"view": ["stops"]}, first=True)
            self.assertEqual(first["items"][0]["id"], 3)
            self.assertNotIn("preference", first["items"][0])
        self.assertEqual(checkins.timeline(self.c, {})["total"], 4)
        self.assertEqual(self.c.execute("SELECT count(*) FROM visits").fetchone()[0], 3)

    def test_keep_intervening_venue_or_photo_even_when_hidden_by_search(self):
        self.put(record(1, 0), record(2, 100, "omit-else", name="Other"), record(3, 200))
        self.assertEqual(self.page(q="tea")["total"], 2)
        self.assertEqual(self.page(venue_at="1")["total"], 2)
        self.put(record(2, 100))
        self.assertEqual(self.page(q="tea")["total"], 1)
        with self.c:
            self.c.execute("UPDATE visits SET started_utc='2025-01-01 00:01:00',"
                           "ended_utc='2025-01-01 00:01:10' WHERE id=1")
        self.assertEqual(self.page(q="tea")["total"], 2)
        self.assertEqual(self.page(q="tea")["stop_counts"]["near_photo_stop"], 0)

    def test_different_id_local_day_offset_or_distant_position_separates_groups(self):
        self.put(record(1, 0), record(2, 1, "omit-other"), record(3, 2, "omit-other", lat=36),
                 record(4, 3, "omit-other", lat=36, offset=360), record(5, 10, offset=None),
                 record(6, 20, offset=None), record(7, 18 * 3600), record(8, 18 * 3600 + 900))
        self.assertEqual(self.page()["total"], 8)
        self.assertIsNone(self.page()["items"][2]["observations"][0]["offset_min"])
        self.assertEqual(self.page(photos="no-photos")["total"], 8)
        self.assertEqual(self.page(photos="same-day")["total"], 0)

    def test_exclude_missing_evidence_and_all_potential_photo_matches(self):
        self.put(record(1, 0, None), record(2, 1, lat=None), record(3, 2, name=None))
        add(self.c, name="Synthetic Other")
        add(self.c, key="second", venue="different")
        counts = self.page()["stop_counts"]
        self.assertEqual((counts["incomplete_venue"], counts["near_photo_stop"], counts["stops"]), (3, 2, 0))
        checkins.link(self.c)
        self.assertEqual(self.page()["stop_counts"], counts)

    def test_pending_and_rejected_checkins_still_overlap_photo_evidence(self):
        add(self.c, name="Synthetic Other")
        self.assertEqual(self.page()["stop_counts"]["near_photo_stop"], 1)
        reconcile.reconcile_all(self.c)
        self.assertEqual(self.page()["stop_counts"]["linked"], 1)
        q = self.c.execute("SELECT id FROM review_questions WHERE kind='checkin'").fetchone()[0]
        review.answer_question(self.c, q, "reject")
        after = self.page()["stop_counts"]
        self.assertEqual((after["linked"], after["near_photo_stop"], after["stops"]), (0, 1, 0))

    def test_only_matching_members_get_credit_for_nearby_dwells(self):
        self.put(record(1, 0, name="Roastery"), record(2, 1, name="Tea"), record(3, 3700, name="Other"))
        with self.c:
            for y in (35, 35.001, 35.02):
                self.c.execute("""INSERT INTO stays(started_at,ended_at,center_lat,center_lon,point_count,created_by)
                    VALUES ('2024-12-31 23:25:00','2025-01-01 00:00:00',?,135,3,'synthetic')""", (y,))
        page = self.page()
        counts = page["stop_counts"]
        self.assertEqual((counts["stops"], counts["with_dwell"], counts["checkins_with_dwell"]), (2, 1, 1))
        a, b = page["items"][1]["observations"]
        self.assertEqual((a["dwells"], a["nearest_dwell_m"], b["dwells"], b["nearest_dwell_m"]), (2, 0, 0, None))
        self.assertEqual(self.page(q="tea")["stop_counts"]["with_dwell"], 0)
        self.assertEqual(self.page(q="roastery")["items"][0]["observations"], [a])
        self.assertEqual(self.page(q="roastery")["items"][0]["id"], a["id"])
        self.assertEqual(self.page(year="2011")["stop_counts"]["included"], 0)
        for mode in ("gps", "repeated"):
            filtered = self.page(support=mode)
            self.assertEqual(filtered["stop_counts"], counts)
            self.assertEqual(filtered["items"], page["items"][1:])
            self.assertEqual(self.page(support=mode, q="tea")["items"], [])
        self.assertEqual(self.page(support="gps", q="roastery")["total"], 1)
        self.assertEqual(self.page(support="repeated", q="roastery")["total"], 0)

    def test_support_is_only_for_stop_views(self):
        for params in ({"support": ["gps"]}, {"support": ["gps"], "view": ["venues"]},
                       {"support": ["gps", "repeated"], "view": ["stops"]},
                       {"support": ["unknown"], "view": ["stops"]}):
            with self.assertRaises(ValueError):
                checkins.timeline(self.c, params)

    def test_private_questions_cite_each_observation_and_keep_filters(self):
        self.put(record(1, 0, name="New Cafe"), record(2, 1), record(3, 3601, offset=None))
        chat = Mock(side_effect=AssertionError("unexpected model request"))
        text = "My check-in stops with multiple check-ins on days without photos in January 2025"
        result = agent.run_agent(self.c, text, chat=chat)
        self.assertFalse(result["agent"]["used"])
        self.assertEqual(result["checkin_filters"], {"view": "stops", "support": "repeated",
                                                    "photos": "no-photos", "month": "01", "year": "2025"})
        self.assertEqual(result["evidence"]["checkins"], [1, 2])
        self.assertNotIn("omit-", str(result))
        self.assertNotIn("preference", str(result))
        self.assertIn("New Cafe", result["answer"])
        self.assertIn("05:45:01 UTC+05:45", result["answer"])
        self.assertIn("duration is unknown", result["answer"])
        item, = result["checkin_stops"]
        self.assertEqual([r["id"] for r in item["observations"]], result["evidence"]["checkins"])
        self.assertEqual(ask.ask(self.c, "My earliest check-in stop")["evidence"]["checkins"], [1, 2])
        last = ask.ask(self.c, "My latest check-in stop")
        self.assertEqual(last["evidence"]["checkins"], [3])
        self.assertIn("local offset unknown", last["answer"])
        self.assertEqual(ask.ask(self.c, "Check-ins by stop at Tea")["evidence"]["checkins"], [3, 2])
        self.assertEqual(ask.ask(self.c, "Check-in stops with GPS support")["status"], "unknown")
        self.assertEqual(agent.run_agent(self.c, text, chat=chat, owner=False)["answer"], "Owner access required.")
        chat.assert_not_called()
