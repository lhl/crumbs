"""Trip boundary decisions on synthetic stops around a fictional home."""

import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import pipeline, trip_boundaries as edges, trip_names
from crumbs.sources import removal
from test_group import HOME, Store, TAIPEI


def archive(s):
    for day in range(1, 14):
        s.photo(f"2025-01-{day:02d} 23:00:00", HOME)
    s.photo("2025-01-17 13:00:00", TAIPEI, offset=480)
    s.photo("2025-01-17 13:05:00", TAIPEI, offset=480)
    s.photo("2025-01-18 13:00:00", TAIPEI, offset=480)
    s.photo("2025-01-18 20:00:00", TAIPEI, offset=480)
    s.photo("2025-01-19 12:00:00", HOME)
    s.photo("2025-01-20 13:00:00", TAIPEI, offset=480)
    s.c.commit()
    pipeline.run(s.c, inference=False)


class TripBoundaryTests(TestCase):
    def setUp(self):
        self.store = Store()
        self.c = self.store.c
        self.addCleanup(self.c.close)
        archive(self.store)

    def members(self):
        result = {}
        for tid, mid in self.c.execute("""SELECT t.trip_id,m.media_id FROM trip_visits t JOIN visit_media m
              ON m.visit_id=t.visit_id ORDER BY t.trip_id,m.media_id"""):
            result.setdefault(tid, []).append(mid)
        return list(result.values())

    def options(self, index=0):
        title = sorted(trip_names.titles(self.c).values(), key=lambda row: row["trip_id"])[index]
        return edges.review(self.c, title["key"])

    def apply(self, index, trip=0):
        page = self.options(trip)
        edit = page["items"][index]
        return edges.change(self.c, edit["key"], page["state"], edit["action"])

    def test_split_join_replay_and_undo_keep_whole_stops(self):
        c = self.c
        self.assertEqual(self.members(), [[14, 15, 16, 17], [19]])
        self.assertEqual([r["action"] for r in self.options()["items"]], ["split", "split", "join"])
        original = dict(c.execute("SELECT * FROM revisions"))
        self.assertEqual(self.apply(0)["rebuilt"], ["trips", "segments"])
        self.assertEqual(self.members(), [[14, 15], [16, 17], [19]])
        self.assertEqual(self.apply(-1, 1)["trips"], 2)
        self.assertEqual(self.members(), [[14, 15], [16, 17, 19]])
        self.assertEqual([tuple(r) for r in c.execute("SELECT days,boundary_source FROM trips ORDER BY id")],
                         [(1, "owner"), (3, "owner")])
        self.assertEqual(self.apply(1, 1)["trips"], 3)
        self.assertEqual(self.members(), [[14, 15], [16], [17, 19]])
        self.assertEqual([r["decision"] for r in edges.review(c)["items"]], ["split", "join", "split"])
        self.assertEqual(pipeline.run(c, inference=False), {})
        revised = dict(c.execute("SELECT * FROM revisions"))
        for table in ("visits", "visit_media", "media_items", "location_records", "visit_resolutions",
                      "review_questions", "visit_place_candidates", "stays"):
            self.assertEqual(revised[table], original[table], table)
        with c:
            c.execute("DELETE FROM pipeline_state WHERE stage='group'")
        pipeline.run(c, inference=False)
        self.assertEqual(self.members(), [[14, 15], [16], [17, 19]])
        self.assertFalse(any(o["detached"] for o in edges.review(c)["items"]))
        self.assertEqual(removal.remove(c, 1)["effects"]["trip_boundaries"], 3)
        for _ in range(3):
            summary = edges.review(c)
            edges.change(c, summary["items"][0]["key"], summary["state"], "clear")
        self.assertEqual(self.members(), [[14, 15, 16, 17], [19]])
        self.assertEqual(removal.remove(c, 1)["effects"]["trip_boundaries"], 0)
        self.assertEqual(edges.review(c)["items"], [])

    def test_reused_ids_and_previously_named_trips(self):
        c = self.c
        title = trip_names.titles(c)[1]
        trip_names.rename(c, 1, title["key"], 0, "My weekend")
        self.assertTrue(self.options()["items"][0]["before"]["named"])
        self.apply(0)
        with self.assertRaises(edges.StaleBoundary):
            edges.review(c, title["key"])
        self.assertEqual(len(trip_names.detached(c, trip_names.titles(c))), 1)
        self.assertNotIn("My weekend", json.dumps(self.options()))
        self.apply(0)
        self.assertEqual(trip_names.titles(c)[1]["name"], "My weekend")

    def test_change_of_photos_or_clocks_detaches_and_does_not_block_clear(self):
        self.apply(0)
        c = self.c
        self.store.photo("2025-01-18 20:05:00", TAIPEI, offset=480)
        c.commit()
        with self.assertRaises(edges.StaleBoundary):
            edges.review(c)
        pipeline.run(c, inference=False)
        self.assertEqual(self.members(), [[14, 15, 16, 17, 20], [19]])
        s = edges.review(c)
        self.assertTrue(s["items"][0]["detached"])
        edges.change(c, s["items"][0]["key"], s["state"], "clear")
        self.assertEqual(edges.review(c)["items"], [])
        self.apply(-1)
        c.execute("UPDATE media_items SET captured_local='2025-01-17 13:01:00' WHERE id=14")
        c.commit()
        pipeline.run(c, inference=False)
        self.assertTrue(edges.review(c)["items"][0]["detached"])
        self.assertEqual(len(self.members()), 2)

    def test_conflict_wrong_action_wrong_store_and_rollback(self):
        c = self.c
        page = self.options()
        key = page["items"][0]["key"]
        for action in ("join", "clear"):
            with self.assertRaises(edges.StaleBoundary):
                edges.change(c, key, page["state"], action)
        with self.assertRaises(ValueError):
            edges.change(c, key, page["state"], "delete")
        other = Store()
        self.addCleanup(other.c.close)
        archive(other)
        with self.assertRaises(edges.StaleBoundary):
            edges.change(other.c, key, page["state"], "split")
        self.assertFalse(edges.review(c)["items"])
        before = list(c.iterdump())
        with patch("crumbs.segments.build", side_effect=RuntimeError()):
            with self.assertRaises(RuntimeError):
                self.apply(0)
        self.assertEqual(list(c.iterdump()), before)
        self.apply(1)
        with self.assertRaises(edges.StaleBoundary):
            edges.change(c, key, page["state"], "split")
        self.assertEqual(len(edges.review(c)["items"]), 1)

    def test_no_boundary_at_simultaneous_stops_or_reuse_after_rename(self):
        c = self.c
        self.store.photo("2025-01-18 13:00:00", (35.68, 139.76), offset=480)
        c.commit()
        pipeline.run(c, inference=False)
        self.assertEqual(c.execute("SELECT count(*) FROM trip_basis WHERE boundary_key IS NULL").fetchone()[0], 2)
        page = self.options()
        self.assertFalse(any(e["before"]["local"] == e["after"]["local"] for e in page["items"]))
        first = trip_names.titles(c)[1]
        trip_names.rename(c, 1, first["key"], 0, "New title")
        with self.assertRaises(edges.StaleBoundary):
            edges.change(c, page["items"][0]["key"], page["state"], "split")
