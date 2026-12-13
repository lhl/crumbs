"""Pipeline planning over synthetic observations and model responses."""
from contextlib import redirect_stdout
from io import StringIO
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

from crumbs import cli, config, db, pipeline, runs
from test_ask_review import build_store


class PipelineTests(TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        db.init_schema(self.c)
        build_store(self.c)
        self.addCleanup(self.c.close)
        model = patch.object(config, "DINOV3_MODEL", "")
        model.start()
        self.addCleanup(model.stop)

    def test_individual_stage_reports_are_json_objects(self):
        parser = cli.parser()
        for stage in pipeline.stages():
            args = parser.parse_args([stage.name])
            with self.subTest(stage=stage.name), redirect_stdout(StringIO()) as out:
                args.handler(self.c, args)
                self.assertIsInstance(json.loads(out.getvalue()), dict)
        args = parser.parse_args(["embed"])
        stats = {"embedded": 3, "seconds": 1.5, "img_per_s": 2.0}
        with patch("crumbs.embed.embed_all", return_value=stats), redirect_stdout(StringIO()) as out:
            args.handler(self.c, args)
            self.assertEqual(json.loads(out.getvalue()), stats)

    def test_noop_then_only_affected_stages(self):
        c = self.c
        expected = ["tz", "group", "trips", "moments", "stays", "segments", "correlate",
                    "place-links", "candidates", "reconcile"]
        self.assertEqual(pipeline.status(c)["stale"], expected)
        with patch("crumbs.classify.classify_one", side_effect=AssertionError("reused previous checkpoint")):
            self.assertEqual(list(pipeline.run(c)), expected)
            self.assertEqual(pipeline.run(c), {})
        c.execute("UPDATE places SET name='Another Cafe'")
        c.commit()
        self.assertEqual(pipeline.status(c)["stale"], ["place-links", "candidates", "reconcile"])
        self.assertEqual(list(pipeline.run(c)), ["place-links", "candidates", "reconcile"])
        c.execute("INSERT INTO checkin_observations(provider,external_id,checked_utc,import_id) "
                  "VALUES ('synthetic','example','2025-11-24 03:00:00',1)")
        c.commit()
        self.assertEqual(list(pipeline.run(c)), ["tz", "place-links", "reconcile"])
        c.execute("UPDATE media_items SET captured_local='2026-01-20 12:00:00' WHERE id=1")
        c.commit()
        self.assertEqual(list(pipeline.run(c)), [s for s in expected if s not in ("stays", "place-links")])
        self.assertEqual(pipeline.status(c)["stale"], [])

    def test_offline_and_restart_after_outage(self):
        c = self.c
        c.execute("DELETE FROM classifications")
        c.execute("DELETE FROM extractions")
        c.commit()
        with patch("crumbs.classify.classify_one", side_effect=URLError("offline")) as offline:
            pipeline.run(c, inference=False)
            offline.assert_not_called()
            with self.assertRaisesRegex(ValueError, "classify incomplete"):
                pipeline.run(c, workers=1)
            self.assertEqual(offline.call_count, 1)
        self.assertEqual(pipeline.status(c)["unfinished_runs"][0]["stage"], "classify")
        item = {"parsed": {"category": "food"}, "raw": {}, "content": ""}
        evidence = {"parsed": {"visible_text": "Synthetic"}, "content": ""}
        with patch("crumbs.classify.classify_one", return_value=item), \
                patch("crumbs.extract.extract_one", side_effect=[evidence, URLError("offline")]):
            with self.assertRaisesRegex(ValueError, "extract incomplete"):
                pipeline.run(c, workers=1)
        self.assertEqual(pipeline.status(c)["pending"]["extract"], 2)
        progress = pipeline.status(c)["unfinished_runs"][0]["progress"]
        self.assertEqual([progress[key] for key in ("total", "saved", "failed")], [3, 1, 1])
        with patch("crumbs.extract.extract_one", return_value=evidence) as retry:
            self.assertEqual(list(pipeline.run(c)), ["extract", "candidates", "reconcile"])
            self.assertEqual(retry.call_count, 2)
        self.assertEqual(pipeline.status(c)["unfinished_runs"], [])
        self.assertEqual(pipeline.run(c), {})

    def test_model_progress_omits_private_and_invalid_values(self):
        progress = {"total": 5, "saved": 2, "failed": 1, "updated_at": "2025-11-24 12:34:56"}
        row = self.c.execute("INSERT INTO runs(stage,created_by) VALUES ('describe','synthetic')").lastrowid

        def report(stats, stage="describe"):
            self.c.execute("UPDATE runs SET stage=?,stats_json=? WHERE id=?", (stage, stats, row))
            return pipeline.status(self.c)["unfinished_runs"][0]

        valid = json.dumps({"progress": {**progress, "filename": "omit"}, "extra": "omit"})
        result = report(valid)
        self.assertEqual(result["progress"], progress)
        self.assertNotIn("omit", json.dumps(result))
        self.assertNotIn("progress", report(valid, "group"))
        for bad in (None, "invalid", "[]", '{"progress":null}', *(
            json.dumps({"progress": progress | values})
            for values in ({"total": 2}, {"saved": True}, {"saved": -1}, {"failed": "omit"}, {"updated_at": "omit"})
        )):
            self.assertNotIn("progress", report(bad))

    def test_transactional_invalidation_and_no_hidden_imports(self):
        pipeline.run(self.c)
        self.c.execute("UPDATE classifications SET labels_json=?", (json.dumps({"category":"trip"}),))
        self.c.rollback()
        self.assertEqual(pipeline.status(self.c)["stale"], [])
        self.assertEqual(pipeline.run(self.c), {})

    def test_trip_refresh_preserves_stop_evidence_and_owner_names(self):
        from crumbs import trip_names
        from test_group import HOME, Store, TAIPEI

        store = Store()
        c = store.c
        self.addCleanup(c.close)
        for day in range(2, 14):
            store.photo(f"2025-01-{day:02d} 23:00:00", HOME)
        store.photo("2025-01-18 13:00:00", TAIPEI, offset=480)
        c.commit()
        pipeline.run(c, inference=False)
        title, = trip_names.titles(c).values()
        saved = trip_names.rename(c, title["trip_id"], title["key"], 0, "Weekend")
        before = dict(c.execute("SELECT * FROM revisions"))
        with c:
            c.execute("UPDATE trips SET name='Changed suggestion'")
        self.assertEqual(pipeline.stale_stages(c), ["trips", "segments"])
        with patch.object(pipeline.group, "build_stops", side_effect=AssertionError("unexpected grouping")):
            done = pipeline.run(c, inference=False)
        self.assertEqual(list(done), ["trips", "segments"])
        self.assertEqual(trip_names.titles(c)[saved["trip_id"]], saved)
        after = dict(c.execute("SELECT * FROM revisions"))
        for name in ("visits", "visit_media", "moments", "visit_place_candidates", "visit_checkins",
                     "visit_resolutions", "review_questions", "trip_names"):
            self.assertEqual(before[name], after[name], name)
        self.assertEqual(pipeline.stale_stages(c), [])

    def test_standalone_group_keeps_old_stops_if_trip_stage_fails(self):
        c = self.c
        pipeline.run(c, inference=False)
        before = dict(c.execute("SELECT * FROM revisions"))
        with patch.object(pipeline.group, "_build_trips", side_effect=ValueError("trip failure")):
            with self.assertRaisesRegex(ValueError, "trip failure"):
                pipeline.group.group_all(c)
        self.assertEqual(dict(c.execute("SELECT * FROM revisions")), before)
        self.assertEqual(pipeline.stale_stages(c), [])

    def test_bulk_stage_page_budget_is_temporary_and_preserves_larger_settings(self):
        c = self.c

        def size():
            return c.execute("PRAGMA cache_size").fetchone()[0]

        c.execute("PRAGMA cache_size=256")
        with runs.run(c, "group", "test"):
            self.assertEqual(size(), -96 * 1024)
        self.assertEqual(size(), 256)
        with self.assertRaisesRegex(ValueError, "rollback"), runs.atomic(c) as batch:
            with runs.run(batch, "candidates", "test"):
                self.assertEqual(size(), -96 * 1024)
                raise ValueError("rollback")
        self.assertEqual(size(), 256)
        with runs.run(c, "sync-foursquare", "test"):
            self.assertEqual(size(), 256)
        for larger in (-128 * 1024, 256 * 1024):
            c.execute(f"PRAGMA cache_size={larger}")
            with runs.run(c, "reconcile", "test"):
                self.assertEqual(size(), larger)
            self.assertEqual(size(), larger)

    def test_atomic_offline_rebuild_rolls_back_all_stages_on_late_failure(self):
        c = self.c
        c.commit()
        expected = [s.name for s in pipeline.stages()]
        initial = list(c.iterdump())
        started = []
        with patch.object(pipeline.reconcile, "_reconcile", side_effect=ValueError("last stage")):
            with self.assertRaisesRegex(ValueError, "last stage"), runs.atomic(c) as batch:
                batch.execute("UPDATE media_items SET captured_offset_min=0")
                pipeline.run(batch, inference=False, progress=lambda name, done: started.append(name))
        self.assertEqual(started, expected)
        self.assertEqual(list(c.iterdump()), initial)
        with runs.atomic(c) as batch:
            self.assertEqual(list(pipeline.run(batch, inference=False)), expected)
            self.assertTrue(c.in_transaction)
        self.assertFalse(c.in_transaction)
        self.assertEqual(pipeline.run(c, inference=False), {})
        self.assertEqual(pipeline.status(c)["unfinished_runs"], [])

    def test_batch_rejects_external_work_and_uncommitted_inputs(self):
        self.c.execute("UPDATE media_items SET captured_offset_min=0")
        with self.assertRaises(ValueError), runs.atomic(self.c):
            self.fail("transaction should not be available")
        self.c.rollback()
        with runs.atomic(self.c) as batch:
            with self.assertRaisesRegex(ValueError, "models"):
                pipeline.run(batch)
            with self.assertRaisesRegex(ValueError, "import photos"):
                pipeline.run(batch, root="unused", inference=False)

    def test_failed_signage_does_not_publish_partial_gps_rebuild(self):
        self.c.commit()
        before = list(self.c.execute("SELECT * FROM visit_place_candidates"))
        self.assertTrue(before)
        with patch.object(pipeline.signage, "match_photos", side_effect=ValueError("signs")):
            with self.assertRaisesRegex(ValueError, "signs"):
                pipeline.places.build_candidates(self.c)
        self.assertEqual(list(self.c.execute("SELECT * FROM visit_place_candidates")), before)
        self.assertEqual(pipeline.status(self.c)["unfinished_runs"][0]["stage"], "candidates")
