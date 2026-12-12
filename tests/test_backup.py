"""Check backup scope and integrity using only generated files."""

from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from crumbs import backup, cli, config, db
from test_ask_review import build_store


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
