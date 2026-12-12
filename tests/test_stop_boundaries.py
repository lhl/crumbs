"""Photo set and clock protection for owner edits to fictional stops."""
import json
from unittest import TestCase
from unittest.mock import patch

from crumbs import corrections, history, pipeline, review, stop_boundaries as edges
from crumbs.sources import removal
from test_group import HOME, Store
from test_trip_boundaries import archive


def sample(s):
    c = s.c
    for time in ("11:30", "11:35", "11:40", "13:00", "13:10", "15:30"):
        s.photo("2025-06-01 " + time + ":00", HOME)
    with c:
        c.execute("INSERT INTO places(id,external_id,name,lat,lon,source) "
                  "VALUES(1,'fiction','Paper Bird',?,?,'synthetic')", HOME)
        c.execute("""INSERT INTO classifications(media_id,model,checkpoint,labels_json)
            SELECT id,'muse-glimmer-30b','one','{"category":"food"}' FROM media_items""")
        c.execute("""INSERT INTO extractions(media_id,model,checkpoint,data_json)
            VALUES(2,'muse-glimmer-30b','one','{"place_name_candidates":[{"name":"Paper Bird"}]}')""")
    pipeline.run(c, inference=False)


class StopEditsTests(TestCase):
    def setUp(self):
        self.store = Store()
        self.c = self.store.c
        self.addCleanup(self.c.close)
        self.c.commit()
        self.c.execute("PRAGMA foreign_keys=ON")
        sample(self.store)

    def visit(self, mid):
        return self.c.execute("SELECT visit_id FROM visit_media WHERE media_id=?", (mid,)).fetchone()[0]

    def apply(self, mid):
        page = edges.review(self.c, self.visit(mid))
        option, = [e for e in page["items"] if e["after"]["id"] == mid]
        result = edges.change(self.c, option["key"], page["state"], option["action"])
        self.assertEqual(pipeline.run(self.c, inference=False), {})
        self.assertFalse(self.c.execute("PRAGMA foreign_key_check").fetchall())
        return result

    def snapshot(self):
        c = self.c
        rows = list(c.execute("SELECT id,boundary_source,photo_count,started_utc,ended_utc,center_lat,center_lon "
                              "FROM visits ORDER BY started_utc,id"))
        result = []
        for row in rows:
            vid = row["id"]
            mids = corrections.visit_media_ids(c, vid)
            evidence = [tuple(r) for r in c.execute("SELECT place_id,evidence,distance_m,score FROM visit_place_candidates "
                                                    "WHERE visit_id=? ORDER BY place_id,evidence", (vid,))]
            ranked = [tuple(r) for r in c.execute("SELECT status,top_place_id,reasons_json FROM visit_resolutions "
                                                 "WHERE visit_id=? ORDER BY created_by", (vid,))]
            moments = [r[0] for r in c.execute("SELECT mm.media_id FROM moment_media mm JOIN current_moments m "
                                               "ON m.id=mm.moment_id WHERE m.visit_id=? ORDER BY mm.media_id", (vid,))]
            self.assertEqual(mids, moments)
            result.append((mids, tuple(row)[1:], evidence, ranked))
        return result

    def test_overlapping_edits_preserve_other_candidates_and_equal_full_reconstruction(self):
        c = self.c
        original = self.snapshot()
        initial = edges.review(c, 1)
        self.assertEqual([e["action"] for e in initial["items"]], ["split", "split", "join"])
        self.assertEqual(initial["items"][-1]["gap_seconds"], 4800)
        self.assertEqual(initial["items"][0]["distance_m"], 0)
        self.assertEqual(history.read(c, {"visit": ["1"]})["stops"][0]["stop_key"], initial["stop_key"])
        with c:
            c.execute("""CREATE TEMP TRIGGER guard_unaffected BEFORE DELETE ON visit_place_candidates
                WHEN OLD.visit_id=3 BEGIN SELECT RAISE(ABORT,'Unrelated candidate was deleted'); END""")
        with patch("crumbs.signage.match_photos", side_effect=AssertionError("unneeded photo matching")):
            result = self.apply(2)
            self.assertNotEqual(result["before"], result["after"])
            self.assertEqual(result["stops"], 4)
            self.assertEqual(result["rebuilt"], ["group", "trips", "moments", "segments", "correlate",
                                                "candidates", "reconcile"])
            result = self.apply(4)
            self.assertEqual(result["before"], result["after"])
            self.apply(5)
        edited = self.snapshot()
        self.assertEqual([r[0] for r in edited], [[1], [2, 3, 4], [5], [6]])
        self.assertEqual([r[1][0] for r in edited], ["owner", "owner", "owner", "inferred"])
        self.assertEqual([x[1] for x in edited[1][2]], ["gps", "signage-text"])
        self.assertEqual(removal.remove(c, 1)["effects"]["stop_boundaries"], 3)
        with c:
            c.execute("DROP TRIGGER guard_unaffected")
            c.execute("DELETE FROM pipeline_state WHERE stage='group'")
        pipeline.run(c, inference=False)
        self.assertEqual(self.snapshot(), edited)
        self.assertFalse(any(e["detached"] for e in edges.review(c)["items"]))
        for mid in (4, 2, 5):
            self.assertEqual(self.apply(mid)["action"], "clear")
        self.assertEqual(self.snapshot(), original)
        self.assertEqual(removal.remove(c, 1)["effects"]["stop_boundaries"], 0)
        self.assertEqual(edges.review(c)["items"], [])

    def test_only_exact_place_answers_follow_an_edited_stop(self):
        c = self.c
        key = history.read(c, {"visit": ["1"]})["stops"][0]["place_review"]
        if "request" in key:
            review.request_review(c, **key["request"])
        qid = c.execute("SELECT id FROM review_questions WHERE visit_id=1").fetchone()[0]
        review.answer_question(c, qid, "name", "Fictional Cafe")
        self.assertTrue(edges.review(c, 1)["items"][0]["before"]["answered"])
        self.apply(4)
        self.assertIsNone(c.execute("SELECT 1 FROM visit_resolutions WHERE created_by='user'").fetchone())
        self.assertEqual(c.execute("SELECT kind FROM review_questions WHERE visit_id=?", (self.visit(1),)).fetchone()[0],
                         "regroup")
        self.apply(4)
        self.assertEqual(c.execute("SELECT status FROM visit_resolutions WHERE created_by='user'").fetchone()[0], "named")
        self.apply(2)
        self.assertEqual(c.execute("SELECT count(*) FROM review_questions WHERE kind='regroup'").fetchone()[0], 2)
        self.assertIsNone(c.execute("SELECT 1 FROM visit_resolutions WHERE created_by='user'").fetchone())
        self.assertEqual(c.execute("SELECT count(*) FROM corrections WHERE status='named'").fetchone()[0], 1)

    def test_revised_clocks_and_membership_detach_until_cleared(self):
        c = self.c
        self.apply(2)
        c.execute("UPDATE media_items SET captured_local='2025-06-01 11:36:00' WHERE id=2")
        c.commit()
        with self.assertRaises(edges.StaleBoundary):
            edges.review(c)
        pipeline.run(c, inference=False)
        self.assertEqual(self.visit(1), self.visit(2))
        self.apply(4)
        self.store.photo("2025-06-01 11:50:00", HOME)
        c.commit()
        pipeline.run(c, inference=False)
        summary = edges.review(c)
        self.assertEqual([i["detached"] for i in summary["items"]], [True, True])
        self.assertEqual(removal.remove(c, 1)["effects"]["stop_boundaries"], 2)
        for _ in range(2):
            page = edges.review(c)
            result = edges.change(c, page["items"][0]["key"], page["state"], "clear")
            self.assertEqual(result["rebuilt"], ["group"])
            self.assertIsNone(result["before"])
        self.assertFalse(edges.review(c)["items"])

    def test_rollback_conflicts_and_archive_specific_state(self):
        c = self.c
        page = edges.review(c, 1)
        self.assertFalse(any(k in json.dumps(page) for k in ("gps_lat", "gps_lon", "source_path", "group_key")))
        key = page["items"][0]["key"]
        for invalid in ("clear", "join"):
            with self.assertRaises(edges.StaleBoundary):
                edges.change(c, key, page["state"], invalid)
        other = Store()
        self.addCleanup(other.c.close)
        sample(other)
        with self.assertRaises(edges.StaleBoundary):
            edges.change(other.c, key, page["state"], "split")
        original = list(c.iterdump())
        with patch("crumbs.reconcile._reconcile", side_effect=RuntimeError("late failure")):
            with self.assertRaisesRegex(RuntimeError, "late failure"):
                edges.change(c, key, page["state"], "split")
        self.assertEqual(original, list(c.iterdump()))
        self.apply(2)
        with self.assertRaises(edges.StaleBoundary):
            edges.change(c, key, page["state"], "split")

    def test_separate_trip_edits_detach_and_return_on_undo(self):
        from crumbs import trip_boundaries, trip_names
        other = Store()
        c = other.c
        self.addCleanup(c.close)
        archive(other)
        title = trip_names.titles(c)[1]
        visit = c.execute("SELECT visit_id FROM visit_media WHERE media_id=14").fetchone()[0]
        trip = trip_boundaries.review(c, title["key"])
        trip_boundaries.change(c, trip["items"][0]["key"], trip["state"], "split")
        page = edges.review(c, visit)
        key, = [e["key"] for e in page["items"] if e["after"]["id"] == 15]
        result = edges.change(c, key, page["state"], "split")
        self.assertTrue(trip_boundaries.review(c)["items"][0]["detached"])
        edges.change(c, key, result["state"], "clear")
        self.assertFalse(trip_boundaries.review(c)["items"][0]["detached"])
