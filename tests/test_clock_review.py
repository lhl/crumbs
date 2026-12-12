"""Reversible per-photo offsets, entirely synthetic."""
from unittest import TestCase
from unittest.mock import patch

from crumbs import clock_review, db, events, photo_search, pipeline, tz
from crumbs.sources import removal
from test_time import _new, _photo, _times


class ClockTests(TestCase):
    def setUp(self):
        self.c = _new()
        self.addCleanup(self.c.close)
        _photo(self.c, 1, "2025-02-02 11:42:00", camera=None)
        _photo(self.c, 2, "2025-02-02 11:45:00", camera=None)
        _photo(self.c, 3, "2025-04-03 21:00:00", offset=60)
        _photo(self.c, 4, "2025-04-03 21:02:00")
        _photo(self.c, 5, "2025-06-01 00:00:00", precision="day")
        self.c.commit()
        pipeline.run(self.c, inference=False)

    def change(self, mid, offset):
        return clock_review.change(self.c, mid, clock_review.read(self.c, mid)["key"], offset)

    def test_missing_offset_one_photo_only_and_reversible_grouping(self):
        c = self.c
        search = photo_search.PhotoSearch()
        def ids(scope):
            return {p["media_id"] for p in search.read(c, {"scope": [scope]})["items"]}
        self.assertEqual(ids("no-offset"), {1, 2})
        self.assertFalse(ids("adjusted"))
        key = clock_review.read(c, 1)["key"]
        for invalid in (True, 2.1, 841, -721, None):
            with self.assertRaises(clock_review.StaleClock):
                clock_review.change(c, 1, key, invalid)
        with self.assertRaises(clock_review.StaleClock):
            clock_review.change(c, 2, key, 345)
        with patch.object(pipeline, "_models", side_effect=AssertionError("must stay offline")):
            result = clock_review.change(c, 1, key, 345)
        self.assertEqual(result["clock"]["utc"], "2025-02-02 05:57:00")
        self.assertEqual(result["clock"]["source"], "owner")
        self.assertEqual(ids("adjusted"), {1})
        self.assertEqual(ids("no-offset"), {2})
        self.assertEqual(ids("estimated"), {4})
        self.assertIn("moments", result["completed"])
        self.assertIsNone(c.execute("SELECT captured_offset_min FROM media_items WHERE id=1").fetchone()[0])
        first, other = events.on_day(c, "2025-02-02")["photos"]
        self.assertTrue(first["visit_id"])
        self.assertIsNone(other["visit_id"])
        self.assertTrue(removal.remove(c, 1)["blocked"])
        self.assertEqual(self.change(1, 0)["clock"]["utc"], "2025-02-02 11:42:00")
        self.assertIsNone(self.change(1, None)["clock"]["utc"])
        with self.assertRaises(clock_review.StaleClock):
            clock_review.change(c, 1, key, 345)  # even after clear
        self.assertFalse(removal.remove(c, 1)["blocked"])
        self.assertEqual(c.execute("SELECT count(*) FROM photo_clock_edits").fetchone()[0], 3)
        self.assertEqual(ids("no-offset"), {1, 2})
        self.assertEqual(pipeline.run(c, inference=False), {})

    def test_preserve_recorded_and_inferred_evidence(self):
        c = self.c
        for mid in (3, 5):
            self.assertFalse(clock_review.read(c, mid)["editable"])
            with self.assertRaises(clock_review.StaleClock):
                self.change(mid, 0)
        original = _times(c)
        saved = self.change(4, -210)["clock"]
        self.assertEqual((saved["offset_min"], saved["automatic_offset_min"]), (-210, 60))
        self.assertEqual(_times(c)[3], original[3])
        self.assertEqual(c.execute("SELECT offset_min FROM tz_estimates WHERE media_id=4").fetchone()[0], 60)
        db.init_schema(c)
        self.assertEqual(clock_review.read(c, 4), saved)
        self.change(4, None)
        self.assertEqual(_times(c), original)
        self.assertFalse(pipeline.stale_stages(c))

    def test_changed_source_or_failed_rebuild(self):
        c = self.c
        with patch("crumbs.group.build_stops", side_effect=RuntimeError("stop")):
            with self.assertRaises(RuntimeError):
                self.change(1, 30)
        self.assertFalse(c.execute("SELECT 1 FROM photo_clock_edits").fetchone())
        self.assertFalse(pipeline.stale_stages(c))
        saved = self.change(1, 30)["clock"]
        with c:
            c.execute("UPDATE media_items SET captured_local='2025-02-02 11:43:00' WHERE id=1")
            tz.estimate(c)
        self.assertIsNone(_times(c)[1]["utc"])
        with self.assertRaises(clock_review.StaleClock):
            clock_review.change(c, 1, saved["key"], None)
        with c:
            c.execute("UPDATE media_items SET captured_local=?,captured_offset_min=480 WHERE id=1", (saved["local"],))
        self.assertEqual(_times(c)[1]["tz_source"], "exif-offset")
        self.assertFalse(clock_review.read(c, 1)["editable"])
        self.assertEqual(self.change(1, None)["clock"]["offset_min"], 480)
