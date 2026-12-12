"""Import previews and removal exercised only in temporary synthetic archives."""
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from crumbs import cli, config, current, db, flighty, foursquare, itinerary, locations, pipeline
from crumbs.sources import ledger, removal
from test_ask_review import build_store
from test_flighty import flight, write_csv
from test_foursquare import checkin
from test_itinerary import calendar, event


class RemovalTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "omit-store.db"
        self.c = self.enterContext(closing(db.connect(self.path)))
        db.init_schema(self.c)
        self.enterContext(patch.object(config, "DB_PATH", self.path))
        self.enterContext(patch.object(foursquare, "access_token", return_value="omit-token"))

    def call(self, *args):
        buf = StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli.main(["remove-import", *map(str, args)]), 0)
        self.assertNotIn("omit", buf.getvalue())
        return json.loads(buf.getvalue())

    def sync(self, *rows, **kw):
        return foursquare.sync(self.c, fetch=lambda *_: (list(rows), len(rows)), **kw)

    def remove(self, batch_id):
        plan = removal.remove(self.c, batch_id)
        result = removal.remove(self.c, batch_id, plan["confirmation"])
        self.assertEqual(result["removed"], batch_id)
        self.assertEqual(result["effects"], plan["effects"])
        self.assertTrue(set(result["rebuilt"]) <= set(plan["effects"]["may_rebuild"]))
        self.assertEqual(list(self.c.execute("PRAGMA foreign_key_check")), [])
        return plan

    def test_cli_preview_edit_and_reimport_after_removal(self):
        self.sync(checkin(1, "omit-original"))
        self.sync(checkin(2), checkin(1, "omit-edited"))
        plan = self.call(2)
        self.assertTrue(plan["effects"]["clear_sync_cursor"])
        self.assertEqual(plan["effects"]["current_replacements"], 1)
        self.assertEqual(plan["batch"]["events"], 2)
        self.assertEqual(self.c.execute("SELECT count(*) FROM checkins").fetchone()[0], 2)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            self.call(2, "--confirm", "not-current")
        self.assertEqual(self.call(2, "--confirm", plan["confirmation"])["removed"], 2)
        self.assertEqual(self.c.execute("SELECT venue_name FROM checkins").fetchone()[0], "omit-original")
        self.assertIsNone(foursquare.coverage(self.c))
        self.assertEqual(len(ledger.read(self.c)["items"]), 1)
        self.assertEqual(tuple(self.c.execute("SELECT kind,source_ref,scope FROM source_imports WHERE id=2").fetchone()),
                         ("removed", "", ""))
        with self.assertRaisesRegex(ValueError, "not found"):
            removal.remove(self.c, 2, plan["confirmation"])
        self.sync(checkin(2), checkin(1, "omit-edited"))
        self.assertEqual([r["id"] for r in ledger.read(self.c)["items"]], [3, 1])

    def test_older_batch_removal_invalidates_newer_sync(self):
        self.sync(checkin(1))
        self.sync(checkin(1))

        def remove_old(*args):
            self.remove(1)

        with self.assertRaisesRegex(ValueError, "Another Foursquare"):
            self.sync(checkin(2), checkin(1), progress=remove_old)
        self.assertIsNone(foursquare.coverage(self.c))
        self.assertEqual(self.sync(checkin(2), checkin(1))["new"], 1)

    def test_stale_confirmation_copies_and_mid_transaction_failure(self):
        self.sync(checkin(1))
        code = removal.remove(self.c, 1)["confirmation"]
        with closing(db.connect(self.root / "copy.db")) as copy:
            self.c.backup(copy)
            with self.assertRaisesRegex(ValueError, "Confirmation"):
                removal.remove(copy, 1, code)
        self.sync(checkin(2), checkin(1))
        with self.assertRaisesRegex(ValueError, "Confirmation"):
            removal.remove(self.c, 1, code)
        self.c.execute("""CREATE TRIGGER test_rollback BEFORE UPDATE ON source_imports
                          BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "interrupted"):
            removal.remove(self.c, 1, removal.remove(self.c, 1)["confirmation"])
        self.assertEqual(self.c.execute("SELECT count(*) FROM checkins").fetchone()[0], 2)
        coverage = foursquare.coverage(self.c)
        assert coverage is not None
        self.assertEqual(coverage["latest_reported"], 2)

    def test_open_links_removed_but_owner_decisions_block(self):
        with self.c:
            build_store(self.c)
        pipeline.run(self.c, inference=False)
        self.sync(checkin(1))
        with self.c:
            self.c.execute("INSERT INTO visit_checkins(visit_id,checkin_id,distance_m,gap_s,created_by) "
                           "VALUES(1,1,1,1,'test')")
            self.c.execute("""INSERT INTO review_questions(visit_id,checkin_id,question,created_by)
                              VALUES(1,1,'test','test')""")
            self.c.execute("""INSERT INTO corrections(media_ids_json,status,answer_json)
                              VALUES('[1]','skipped','{"checkin_id":1}')""")
        plan = removal.remove(self.c, 2)
        self.assertTrue(plan["blocked"])
        self.assertNotIn("confirmation", plan)
        with self.assertRaisesRegex(ValueError, "dependencies"):
            removal.remove(self.c, 2, "stale")
        with self.c:
            self.c.execute("DELETE FROM corrections")
        plan = self.remove(2)
        self.assertEqual(plan["effects"]["open_questions"], 1)
        self.assertEqual(plan["effects"]["visit_links"], 1)
        self.assertFalse(self.c.execute("SELECT 1 FROM review_questions WHERE checkin_id IS NOT NULL").fetchone())
        # Check-in clocks can affect all photo stages. Only changed outputs propagate.
        self.assertEqual(plan["effects"]["may_rebuild"], [s.name for s in pipeline.stages() if s.name != "stays"])
        self.assertEqual(pipeline.run(self.c, inference=False), {})

    def test_history_only_does_not_clear_sync_or_displace_primary(self):
        self.sync(checkin(1))
        before = foursquare.coverage(self.c)
        path = self.root / "omit-file.json"
        path.write_text(json.dumps([checkin(1, "Former")]))
        foursquare.import_file(self.c, path, historical=True)
        plan = self.remove(2)
        self.assertEqual(plan["batch"]["events"], 0)
        self.assertFalse(plan["effects"]["clear_sync_cursor"])
        self.assertEqual(plan["effects"]["may_rebuild"], [])
        self.assertEqual(foursquare.coverage(self.c), before)
        self.assertEqual(foursquare.import_file(self.c, path, historical=True)["historical"], 1)
        self.assertTrue(path.is_file())

    def test_plan_and_flight_cancellations_can_expose_earlier_versions(self):
        path = self.root / "omit-file.ics"
        csv = self.root / "omit-file.csv"
        for i in range(2):
            path.write_text(calendar(event("f", "ZZ345 AAA to BBB", sequence=i,
                                           extra="STATUS:CANCELLED\n" if i else "")))
            itinerary.import_tripit(self.c, path)
            write_csv(csv, flight(Canceled="true" if i else "false"))
            flighty.import_flighty(self.c, csv)
        self.assertEqual(len(itinerary.events(self.c)), 0)
        for i in (3, 4):
            self.assertEqual(self.remove(i)["effects"]["current_replacements"], 1)
        self.assertEqual(len(itinerary.events(self.c)), 2)
        self.assertTrue(path.is_file() and csv.is_file())

    def test_relinked_original_detaches_without_losing_photo_or_source(self):
        path = self.root / "omit-file.jpg"
        path.write_bytes(b"synthetic")
        with self.c:
            build_store(self.c)
            self.c.execute("""INSERT INTO source_imports(kind,scope,source_ref)
                              VALUES('photo-locations','relocated originals','omit')""")
            self.c.execute("INSERT INTO media_locations(media_id,source_path,import_id) VALUES(1,?,2)", (str(path),))
        self.assertEqual(self.remove(2)["batch"]["retained"], {"alternate_paths": 1})
        self.assertTrue(path.is_file())
        self.assertEqual(self.c.execute("SELECT count(*) FROM media_items").fetchone()[0], 3)

    def test_mixed_source_batch_fails_closed(self):
        self.sync(checkin(1))
        with self.c:
            self.c.execute("""INSERT INTO media_items(content_hash,source_path,rel_path,import_id)
                              VALUES('synthetic','omit','omit',1)""")
        plan = removal.remove(self.c, 1)
        self.assertIn("another source", plan["blocked"][0])
        self.assertNotIn("confirmation", plan)

    def test_gps_removal_rebuilds_affected_stages_and_keeps_other_source(self):
        path = self.root / "omit.geojson"
        points = [{"type": "Feature", "properties": {"ts": 1735689600000 + i * 600000},
                   "geometry": {"type": "Point", "coordinates": [135, 35]}} for i in range(5)]
        path.write_text(json.dumps({"type": "FeatureCollection", "features": points}))
        locations.import_wanderings(self.c, path)
        current.record(self.c, 40, 140)
        with patch("crumbs.tz.zone_at", return_value="UTC"):
            pipeline.run(self.c, inference=False)
            self.assertEqual(len(list(self.c.execute("SELECT * FROM stays"))), 1)
            preview = self.call(1)
            self.assertFalse(preview["effects"]["affects_current_position"])
            self.assertIn("group", preview["effects"]["may_rebuild"])
            self.assertIn("stays", preview["effects"]["may_rebuild"])
            result = self.call(1, "--confirm", preview["confirmation"])
            self.assertIn("stays", result["rebuilt"])
            self.assertEqual(pipeline.status(self.c)["stale"], [])
            self.assertIsNotNone(current.latest(self.c))
            self.assertEqual(self.c.execute("SELECT count(*) FROM stays").fetchone()[0], 0)
            self.assertTrue(self.remove(2)["effects"]["affects_current_position"])
            self.assertIsNone(current.latest(self.c))
            self.assertEqual(locations.import_wanderings(self.c, path)["new_points"], 5)
            current.record(self.c, 35, 135)
            self.assertEqual([b["id"] for b in ledger.read(self.c)["items"]], [4, 3])
            self.assertIsNotNone(current.latest(self.c))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "removed"), self.c:
            self.c.execute("UPDATE location_records SET import_id=2 WHERE source='owner-device'")

    def test_rebuild_failure_restores_source_and_previous_history(self):
        with self.c:
            build_store(self.c)
        current.record(self.c, 35, 135)
        pipeline.run(self.c, inference=False)
        plan = removal.remove(self.c, 2)
        before = list(self.c.iterdump())
        with patch.object(pipeline.reconcile, "_reconcile", side_effect=RuntimeError("stop")):
            with self.assertRaisesRegex(RuntimeError, "stop"):
                removal.remove(self.c, 2, plan["confirmation"])
        self.assertEqual(before, list(self.c.iterdump()))
        self.assertIsNotNone(current.latest(self.c))
        current.record(self.c, 35.1, 135)
        with self.assertRaisesRegex(ValueError, "Confirmation"):
            removal.remove(self.c, 2, plan["confirmation"])

    def test_remove_photos_and_outputs_without_touching_another_batch(self):
        with self.c:
            build_store(self.c)
            self.c.execute("UPDATE visits SET created_by='group-synthetic'")
            self.c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES('photos','omit','omit')")
            self.c.execute("UPDATE media_items SET import_id=2 WHERE id=3")
            self.c.execute("INSERT INTO embeddings(media_id,model,dim,vector) VALUES(3,'test',1,zeroblob(4))")
            self.c.execute("INSERT INTO labels(media_id,field,value) VALUES(1,'category','food')")
        pipeline.run(self.c, inference=False)
        self.assertTrue(removal.remove(self.c, 1)["blocked"])
        with patch.object(pipeline, "_models", side_effect=AssertionError("unexpected model call")):
            effects = self.remove(2)["effects"]
        self.assertEqual(effects["files_deleted"], 0)
        for table in ("classifications", "extractions", "embeddings"):
            self.assertEqual(effects["photo_outputs"][table], 1)
            self.assertFalse(self.c.execute(f"SELECT 1 FROM {table} WHERE media_id=3").fetchone())
        self.assertEqual(self.c.execute("SELECT count(*) FROM labels").fetchone()[0], 1)
        self.assertEqual(self.c.execute("SELECT count(*) FROM media_items").fetchone()[0], 2)
        self.assertEqual(self.c.execute("SELECT count(*) FROM current_moments").fetchone()[0], 2)
        self.assertEqual(pipeline.status(self.c)["stale"], [])

    def test_photo_preview_refuses_unrelated_paths_scans_and_saved_decisions(self):
        with self.c:
            build_store(self.c)
            self.c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES('photo-locations','s','s')")
            self.c.execute("INSERT INTO media_locations(media_id,source_path,import_id) VALUES(1,'omit',2)")
            self.c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES('sam','s','s')")
            self.c.execute("INSERT INTO runs(stage,created_by) VALUES('regions','test')")
            self.c.execute("""INSERT INTO region_scans(media_id,import_id,run_id,model,prompts_json)
                              VALUES(1,3,1,'test','{}')""")
        plan = removal.remove(self.c, 1)
        self.assertNotIn("confirmation", plan)
        self.assertEqual(plan["effects"]["alternate_paths"], [{"id": 2, "rows": 1}])
        self.assertEqual(plan["effects"]["scans"], [{"id": 3, "rows": 1}])
        self.remove(2)
        self.remove(3)
        self.assertIn("outside automatic grouping", removal.remove(self.c, 1)["blocked"][0])
        with self.c:
            self.c.execute("UPDATE visits SET created_by='group-synthetic'")
        code = removal.remove(self.c, 1)["confirmation"]
        self.c.execute("INSERT INTO corrections(media_ids_json,status,answer_json) VALUES('[1]','named','{}')")
        self.c.commit()
        with self.assertRaisesRegex(ValueError, "dependencies"):
            removal.remove(self.c, 1, code)
        self.assertEqual(removal.remove(self.c, 1)["effects"]["corrections"], 1)
