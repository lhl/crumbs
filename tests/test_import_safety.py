"""Recover interrupted imports without modifying originals."""
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from crumbs import config, db, images, importer


@skipUnless(shutil.which(images.MAGICK) and shutil.which("exiftool"), "needs image tools")
class PhotoTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.input = root / "photos"
        self.input.mkdir()
        self.photo = self.input / "mixed\n-options 夏.jpg"
        subprocess.run([images.MAGICK, "-size", "15x15", "xc:green", str(self.photo)], check=True)
        self.output = root / "store"
        self.store = self.output / "crumbs.db"
        self.analysis = self.output / "analysis"
        self.dest = self.analysis / (importer.content_hash(self.photo) + ".jpg")

    def test_duplicate_retry_recovers_a_truncated_jpeg_and_never_touches_the_original(self):
        original = self.photo.read_bytes()
        env = dict(os.environ, CRUMBS_DB=str(self.store), CRUMBS_DATA_DIR=str(self.output))
        command = [sys.executable, "-m", "crumbs.cli", "import-photos", str(self.input)]
        subprocess.run(command, env=env, capture_output=True, check=True)
        self.assertTrue(importer._complete_jpeg(self.dest))
        self.dest.write_bytes(b"\xff\xd8unfinished")
        result = subprocess.run(command, env=env, capture_output=True, check=True)
        self.assertIn(b"'duplicate': 1", result.stdout)
        self.assertTrue(importer._complete_jpeg(self.dest))
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.photo.read_bytes(), original)
        conn = db.connect(self.store)
        self.addCleanup(conn.close)
        self.assertEqual([tuple(r) for r in conn.execute("SELECT rel_path,width FROM media_items")],
                         [(self.photo.name, 15)])
        (self.input / "not-a-real-photo.jpg").write_bytes(b"damaged")
        failed = subprocess.run(command, env=env, capture_output=True)
        self.assertEqual(failed.returncode, 1)
        self.assertIn(b"'analysis_failed': 1", failed.stdout)
        self.assertNotIn(b"not-a-real-photo", failed.stdout + failed.stderr)

    def test_partial_conversion_is_never_published(self):
        def broken(cmd, **opts):
            Path(cmd[-1]).write_bytes(b"\xff\xd8")
            raise subprocess.CalledProcessError(1, cmd)

        with patch("crumbs.importer.subprocess.run", side_effect=broken):
            self.assertFalse(importer.make_analysis_image(self.photo, self.dest))
        self.assertEqual(list(self.analysis.iterdir()), [])
        self.assertTrue(importer.make_analysis_image(self.photo, self.dest))

    def test_conversion_does_not_lock_database_and_incomplete_gps_stays_unknown(self):
        c = db.connect(self.store)
        self.addCleanup(c.close)
        db.init_schema(c)
        other = sqlite3.connect(self.store, timeout=.1)
        self.addCleanup(other.close)

        def convert(*_args):
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            return True

        for i, gps in enumerate(({"GPSLatitude": 25}, {"GPSLatitude": 100, "GPSLongitude": 90})):
            self.photo.write_bytes(bytes([i]))
            with patch.object(config, "ANALYSIS_DIR", self.analysis), \
                    patch.object(importer, "read_exif", return_value={str(self.photo): gps}), \
                    patch.object(importer, "make_analysis_image", side_effect=convert):
                self.assertEqual(importer.import_photos(c, self.input, "test")["inserted"], 1)
        self.assertEqual([tuple(r) for r in c.execute("SELECT gps_lat,gps_lon FROM media_items")], [(None, None)] * 2)
