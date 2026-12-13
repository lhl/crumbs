"""Check backup scope and integrity using only generated files."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from crumbs import api, backup, cli, config, db
from crumbs.sources import files
from test_ask_review import build_store
from test_foursquare import checkin
from test_netguard import _Server


class BackupTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "omit #? name"
        self.images = self.root / "analysis"
        self.images.mkdir(parents=True)
        self.path = self.root / "live.db"
        self.snapshots = self.root / "backups"
        self.enterContext(patch.multiple(config, DATA_DIR=self.root, DB_PATH=self.path, ANALYSIS_DIR=self.images))
        self.live = self.enterContext(closing(db.connect(self.path)))
        db.init_schema(self.live)
        build_store(self.live)
        with self.live:
            self.live.execute("UPDATE visits SET status='synthetic' WHERE id=1")

    def photos(self):
        for n in (1, 2, 3):
            Image.new("RGB", (6, 5), "pink").save(self.images / f"hash{n}.jpg")

    def invoke(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(list(map(str, args))), 0)
        self.assertNotIn("omit", out.getvalue())
        return json.loads(out.getvalue())

    def web(self):
        with patch.dict(os.environ, CRUMBS_AGENT_TOKEN="agent", CRUMBS_API_TOKEN="owner"):
            self.server = _Server(api.create_app(db.ThreadLocalConnection(self.path)))
        self.addCleanup(self.server.close)
        return {"scope": "database", "confirmation": self.web_status()["confirmation"]}

    def web_status(self):
        response, body = self.server.request("GET", "/v1/storage", {"Authorization": "Bearer owner"})
        self.assertEqual(response.status, 200)
        self.assertNotIn(b"omit", body)
        return json.loads(body)["database_backup"]

    def post(self, data, expected=200, token="owner", path="/v1/backups"):
        response, body = self.server.request("POST", path, {"Authorization": "Bearer " + token,
                                            "Content-Type": "application/json"}, json.dumps(data))
        self.assertEqual(response.status, expected, body)
        self.assertNotIn(b"omit", body)
        return json.loads(body)

    def test_web_backs_up_the_served_connection_once_to_the_default_destination(self):
        self.photos()
        data = self.web()
        self.post(data, 403, "agent")
        self.post(data, 401, "wrong")
        self.post(data, 403, path="/v1/backups?tier=0")
        self.post({**data, "scope": "analysis"}, 400)
        self.post({**data, "directory": "omit"}, 400)
        self.post({"scope": "database"}, 400)
        self.assertFalse(self.snapshots.exists())
        with patch.object(config, "DB_PATH", self.root / "unused.db"):
            record = self.post(data)
        self.assertFalse(record["analysis_included"])
        self.assertEqual(record["photos"], 3)
        self.assertEqual(self.web_status()["last_verified"], record)
        self.assertEqual(self.web_status()["state"], "done")
        self.post(data, 409)
        snap = self.snapshots / record["snapshot"]
        self.assertEqual(list(self.snapshots.iterdir()), [snap])
        self.assertEqual(self.invoke("verify-backup", snap), record)
        self.assertFalse((snap / "analysis").exists())

    def test_web_space_rechecked_and_partial_writes_cleaned_up(self):
        data = self.web()
        needed = self.web_status()["required_free_bytes"]
        self.assertGreater(needed, self.invoke("storage")["database_bytes"])
        with patch("crumbs.backup.shutil.disk_usage", return_value=Mock(free=needed - 1)):
            self.assertIsNone(self.web_status()["confirmation"])
            self.post(data, 507)
            self.assertFalse(self.snapshots.exists())
        self.post(data, 409)
        data["confirmation"] = self.web_status()["confirmation"]
        with patch("crumbs.backup._sync_directory", side_effect=OSError("omit")):
            self.post(data, 503)
        self.assertFalse(list(self.snapshots.iterdir()))
        self.assertEqual(self.web_status()["state"], "failed")
        self.assertIsNone(self.web_status()["last_verified"])
        self.post(data, 409)
        self.post({**data, "confirmation": self.web_status()["confirmation"]})

    def test_web_snapshot_serializes_with_other_archive_operations(self):
        data = self.web()
        started, release = Event(), Event()
        create = backup.create_database

        def pause(c):
            started.set()
            self.assertTrue(release.wait(timeout=4))
            return create(c)

        with patch.object(backup, "create_database", pause), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.post, data)
            try:
                self.assertTrue(started.wait(timeout=3))
                self.assertEqual(self.web_status()["state"], "running")
                self.assertIsNone(self.web_status()["confirmation"])
                self.post(data, 409)
                self.post({"scope": "derived"}, 409, path="/v1/rebuild")
            finally:
                release.set()
            saved = first.result()
        self.assertEqual(self.web_status()["last_verified"], saved)
        self.assertEqual(len(list(self.snapshots.iterdir())), 1)

    def test_cli_sees_committed_wal_and_never_initializes_a_missing_store(self):
        self.assertTrue(self.path.with_name("live.db-wal").stat().st_size)
        self.live.execute("UPDATE visits SET status='uncommitted' WHERE id=1")
        record = self.invoke("backup")
        self.assertFalse(record["analysis_included"])
        self.assertEqual(record["photos"], 3)
        snap = self.snapshots / record["snapshot"]
        self.assertEqual({p.name for p in snap.iterdir()}, {"crumbs.db", backup.MANIFEST})
        with closing(sqlite3.connect(snap / "crumbs.db")) as c:
            self.assertEqual(c.execute("SELECT status FROM visits WHERE id=1").fetchone()[0], "synthetic")
        self.assertTrue(self.live.in_transaction)
        missing = self.root / "absent.db"
        with patch.object(config, "DB_PATH", missing):
            self.assertEqual(self.invoke("verify-backup", snap), record)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                cli.main(["backup"])
            self.assertFalse(missing.exists())
        self.assertEqual(list(self.snapshots.iterdir()), [snap])

    def test_storage_estimates_committed_pages_and_referenced_images_only(self):
        self.photos()
        extra = self.images / "unused.jpg"
        extra.write_bytes(b"ignored")
        target = self.root / "another" / "new"
        report = self.invoke("storage", target)
        self.assertFalse(target.exists())
        self.assertEqual(report["data_directory"], "custom")
        self.assertTrue(report["separate_database"])
        self.assertTrue(report["same_volume"])
        self.assertEqual(report["database_bytes"], self.live.execute("PRAGMA page_count").fetchone()[0] *
                         self.live.execute("PRAGMA page_size").fetchone()[0])
        self.assertEqual(report["analysis_referenced"], 3)
        self.assertEqual(report["analysis_unavailable"], 0)
        self.assertEqual(report["analysis_bytes"], sum(p.stat().st_size for p in self.images.glob("hash*.jpg")))
        self.assertTrue(report["with_analysis_fits_estimate"])
        self.assertTrue(report["database_fits_estimate"])
        missing = self.root / "missing.db"
        with patch.object(config, "DB_PATH", missing), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            cli.main(["storage"])
        self.assertFalse(missing.exists())

    def test_estimate_distinguishes_unknown_from_insufficient_space(self):
        self.photos()
        with patch("crumbs.backup.shutil.disk_usage") as disk:
            disk.return_value.free = 1
            report = self.invoke("storage")
            self.assertFalse(report["database_fits_estimate"])
            self.assertFalse(report["with_analysis_fits_estimate"])
            with patch("crumbs.backup._create_file", side_effect=AssertionError("started copying")), \
                    redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit):
                cli.main(["backup", "--with-analysis"])
            self.assertIn("images alone", err.getvalue())
            self.assertFalse(self.snapshots.exists())
        (self.images / "hash1.jpg").unlink()
        (self.images / "hash2.jpg").unlink()
        (self.images / "hash2.jpg").symlink_to(self.images / "hash3.jpg")
        report = self.invoke("storage")
        self.assertEqual(report["analysis_unavailable"], 2)
        self.assertEqual(report["analysis_bytes"], (self.images / "hash3.jpg").stat().st_size)
        self.assertIsNone(report["with_analysis_fits_estimate"])

    def test_private_permissions_and_only_current_images_included(self):
        self.photos()
        (self.images / "unused.jpg").write_bytes(b"omit")
        (self.root / ".env").write_bytes(b"omit")
        record = self.invoke("backup", self.snapshots, "--with-analysis")
        snap = self.snapshots / record["snapshot"]
        self.assertTrue(record["analysis_included"])
        self.assertGreater(record["analysis_bytes"], 0)
        self.assertEqual({p.name for p in snap.iterdir()}, {"crumbs.db", backup.MANIFEST, "analysis"})
        self.assertEqual(len(list((snap / "analysis").iterdir())), 3)
        if os.name == "posix":
            for p in [snap, *snap.rglob("*")]:
                self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700 if p.is_dir() else 0o600)
        self.assertEqual(self.invoke("verify-backup", snap), record)
        photo = snap / "analysis/hash2.jpg"
        Image.new("RGB", (6, 5), "blue").save(photo)
        with self.assertRaises(ValueError):
            backup.verify(snap)
        photo.unlink()
        with self.assertRaises(ValueError):
            backup.verify(snap)

    def test_reject_modified_database_journal_or_incomplete_manifest(self):
        snap = self.snapshots / self.invoke("backup")["snapshot"]
        journal = snap / "crumbs.db-wal"
        journal.touch()
        with self.assertRaises(ValueError):
            backup.verify(snap)
        journal.unlink()
        with closing(sqlite3.connect(snap / "crumbs.db")) as c, c:
            c.execute("UPDATE visits SET status='later'")
        with self.assertRaises(ValueError):
            backup.verify(snap)
        (snap / backup.MANIFEST).unlink()
        with self.assertRaises(ValueError):
            backup.verify(snap)

    def test_missing_malformed_or_linked_image_preserves_completed_backup(self):
        snap = self.snapshots / self.invoke("backup")["snapshot"]
        def refused():
            with self.assertRaises(ValueError):
                backup.create(self.snapshots, with_analysis=True)
            self.assertEqual(list(self.snapshots.iterdir()), [snap])
            self.assertTrue(backup.verify(snap)["verified"])

        refused()
        self.photos()
        first = self.images / "hash1.jpg"
        first.write_bytes(b"not a JPEG")
        refused()
        first.unlink()
        first.symlink_to(self.images / "hash2.jpg")
        refused()
        with self.live:
            self.live.execute("UPDATE media_items SET content_hash='../outside' WHERE id=1")
        refused()

    def test_reject_dangling_foreign_keys_and_interrupted_write(self):
        with patch("crumbs.backup._sync_directory", side_effect=OSError("omit")):
            with self.assertRaises(OSError):
                backup.create(self.snapshots)
        self.assertFalse(list(self.snapshots.iterdir()))
        self.live.execute("PRAGMA foreign_keys=OFF")
        with self.live:
            self.live.execute("UPDATE media_items SET import_id=9999")
        with self.assertRaises(ValueError):
            backup.create(self.snapshots)
        self.assertFalse(list(self.snapshots.iterdir()))

    def test_restore_is_separate_with_only_verified_files(self):
        self.photos()
        for mode in ((), ("--with-analysis",)):
            snap = self.snapshots / self.invoke("backup", self.snapshots, *mode)["snapshot"]
            unrelated = snap / "unrelated.txt"
            unrelated.write_bytes(b"omit")
            dest = self.root / ("with-images" if mode else "database")
            restored = self.invoke("restore-backup", snap, dest)
            self.assertTrue(restored["restored"])
            self.assertEqual(restored["analysis_included"], bool(mode))
            self.assertFalse((dest / backup.MANIFEST).exists())
            self.assertFalse((dest / unrelated.name).exists())
            self.assertEqual(len(list((dest / "analysis").glob("*.jpg"))), 3 if mode else 0)
            with closing(db.connect(dest / "crumbs.db")) as copy, copy:
                db.init_schema(copy)
                copy.execute("UPDATE visits SET status='restored' WHERE id=1")
            self.assertEqual(self.live.execute("SELECT status FROM visits WHERE id=1").fetchone()[0], "synthetic")
            self.assertTrue(backup.verify(snap)["verified"])
            with self.assertRaises(ValueError):
                backup.restore(snap, dest)
            with closing(sqlite3.connect(dest / "crumbs.db")) as copy:
                self.assertEqual(copy.execute("SELECT status FROM visits WHERE id=1").fetchone()[0], "restored")

    def test_restore_refuses_overlap_and_checks_images_before_publication(self):
        self.photos()
        snap = self.snapshots / self.invoke("backup", self.snapshots, "--with-analysis")["snapshot"]
        empty = self.root / "empty"
        empty.mkdir()
        for existing in (self.root, self.path, snap, snap / "nested", empty):
            with self.assertRaises(ValueError):
                backup.restore(snap, existing)
        target = self.root / "recovered"
        (snap / "analysis/hash2.jpg").unlink()
        with self.assertRaises(ValueError):
            backup.restore(snap, target)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.root.glob(".crumbs-restore-*")))
        self.assertFalse(list(empty.iterdir()))

    def test_restore_pairs_a_web_backup_with_images_from_an_earlier_snapshot(self):
        self.photos()
        full = self.invoke("backup", "--with-analysis")
        images = self.snapshots / full["snapshot"]
        with self.live:
            self.live.execute("UPDATE visits SET status='revised' WHERE id=1")
        record = self.post(self.web())
        latest = self.snapshots / record["snapshot"]
        dest = self.root / "recovered"
        result = self.invoke("restore-backup", latest, dest, "--analysis-from", images)
        self.assertEqual(result["snapshot"], latest.name)
        self.assertEqual(result["analysis_snapshot"], images.name)
        self.assertTrue(result["restored"] and result["verified"] and result["analysis_included"])
        self.assertEqual(result["analysis_bytes"], full["analysis_bytes"])
        with closing(sqlite3.connect(dest / "crumbs.db")) as c:
            self.assertEqual(c.execute("SELECT status FROM visits WHERE id=1").fetchone()[0], "revised")
        self.assertEqual(len(list((dest / "analysis").iterdir())), 3)
        for file in (dest / "analysis").iterdir():
            donor = images / "analysis" / file.name
            self.assertFalse(file.samefile(donor))
            self.assertEqual(file.read_bytes(), donor.read_bytes())
        self.assertEqual(backup.verify(latest), record)
        self.assertEqual(backup.verify(images), full)

    def test_paired_restore_requires_matching_keys_and_bytes_even_at_same_count(self):
        self.photos()
        images = self.snapshots / self.invoke("backup", "--with-analysis")["snapshot"]
        latest = self.snapshots / self.invoke("backup")["snapshot"]
        dest = self.root / "recovered"
        with self.live:
            self.live.execute("UPDATE media_items SET content_hash='other' WHERE content_hash='hash1'")
        other = self.snapshots / self.invoke("backup")["snapshot"]
        # Even a spare file with identical bytes cannot substitute a different photo.
        photo = images / "analysis/hash1.jpg"
        (images / "analysis/other.jpg").write_bytes(photo.read_bytes())
        with self.assertRaisesRegex(ValueError, "does not match"):
            backup.restore(other, dest, analysis_from=images)
        Image.new("RGB", (6, 5), "blue").save(photo)
        with redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit):
            cli.main(["restore-backup", str(latest), str(dest), "--analysis-from", str(images)])
        self.assertIn("matching image snapshot", err.getvalue())
        self.assertNotIn("omit", err.getvalue())
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.root.glob(".crumbs-restore-*")))

    def test_paired_restore_checks_scope_destination_and_space_before_copying(self):
        self.photos()
        full = self.invoke("backup", "--with-analysis")
        images = self.snapshots / full["snapshot"]
        record = self.invoke("backup")
        latest = self.snapshots / record["snapshot"]
        target = self.root / "new" / "recovered"
        free = full["analysis_bytes"] + record["database_bytes"] - 1
        with patch.object(backup, "_copy", side_effect=AssertionError("started copying")):
            for source, donor, dest in ((latest, latest, target), (images, images, target),
                                        (latest, images, images / "nested"), (latest, images, latest / "nested")):
                with self.assertRaises(ValueError):
                    backup.restore(source, dest, analysis_from=donor)
                self.assertFalse(dest.exists())
            with patch("crumbs.backup.shutil.disk_usage", return_value=Mock(free=free)), \
                    self.assertRaises(backup.InsufficientSpace):
                backup.restore(latest, target, analysis_from=images)
            self.assertFalse(target.parent.exists())

    def test_empty_archive_can_include_an_empty_analysis_set(self):
        empty = self.root / "unused.db"
        with closing(db.connect(empty)) as c:
            db.init_schema(c)
        with patch.multiple(config, DB_PATH=empty, ANALYSIS_DIR=self.root / "absent"):
            snap = self.snapshots / self.invoke("backup", "--with-analysis")["snapshot"]
        dest = self.root / "recovered"
        self.assertEqual(backup.restore(snap, dest)["photos"], 0)
        self.assertFalse(list((dest / "analysis").iterdir()))

    def test_import_approval_does_not_travel_with_snapshot(self):
        data = json.dumps([checkin(9)]).encode()
        original = files.import_file(self.live, "foursquare", data)["confirm"]
        snap = self.snapshots / self.invoke("backup")["snapshot"]
        recovered = self.root / "recovered"
        backup.restore(snap, recovered)
        with closing(db.connect(recovered / "crumbs.db")) as other:
            db.init_schema(other)
            with self.assertRaises(files.StalePreview):
                files.import_file(other, "foursquare", data, original)
            self.assertEqual(other.execute("SELECT count(*) FROM checkins").fetchone()[0], 0)
            fresh = files.import_file(other, "foursquare", data)
            self.assertNotIn(str(recovered), json.dumps(fresh))
            self.assertNotEqual(original, fresh["confirm"])
            self.assertEqual(files.import_file(other, "foursquare", data, fresh["confirm"])["writes"], 1)
