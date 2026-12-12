"""Recover interrupted imports without modifying originals."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from crumbs import config, current, db, home, images, importer, locations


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
        self.assertEqual(json.loads(result.stdout)["duplicate"], 1)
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
        self.assertEqual(json.loads(failed.stdout)["analysis_failed"], 1)
        self.assertNotIn(b"not-a-real-photo", failed.stdout + failed.stderr)

    def test_import_pairs_create_date_with_digitized_offset(self):
        subprocess.run(["exiftool", "-n", "-overwrite_original", "-CreateDate=2025:03:08 22:15:00",
                        "-OffsetTimeOriginal=-04:00", "-OffsetTimeDigitized=+05:45", str(self.photo)],
                       capture_output=True, check=True)
        env = dict(os.environ, CRUMBS_DB=str(self.store), CRUMBS_DATA_DIR=str(self.output))
        subprocess.run([sys.executable, "-m", "crumbs.cli", "import-photos", str(self.input)],
                       capture_output=True, check=True, env=env)
        c = db.connect(self.store)
        self.addCleanup(c.close)
        self.assertEqual(tuple(c.execute("SELECT local,offset_min,utc FROM current_media_time").fetchone()),
                         ("2025-03-08 22:15:00", 345, "2025-03-08 16:30:00"))

    def test_partial_conversion_is_never_published(self):
        def broken(cmd, **opts):
            Path(cmd[-1]).write_bytes(b"\xff\xd8")
            raise subprocess.CalledProcessError(1, cmd)

        with patch("crumbs.importer.subprocess.run", side_effect=broken):
            self.assertFalse(importer.make_analysis_image(self.photo, self.dest))
        self.assertEqual(list(self.analysis.iterdir()), [])
        self.assertTrue(importer.make_analysis_image(self.photo, self.dest))

    def test_withdrawal_keeps_original_and_cache_and_does_not_reuse_old_ids(self):
        from crumbs.sources import removal

        c = db.connect(self.store)
        self.addCleanup(c.close)
        db.init_schema(c)
        with patch.object(config, "ANALYSIS_DIR", self.analysis):
            old = self.photo.read_bytes()
            self.assertEqual(importer.import_photos(c, self.input, "test")["inserted"], 1)
            plan = removal.remove(c, 1)
            removal.remove(c, 1, plan["confirmation"])
            self.assertEqual(self.photo.read_bytes(), old)
            self.assertTrue(self.dest.is_file())
            self.assertIsNone(c.execute("SELECT 1 FROM media_items").fetchone())
            subprocess.run([images.MAGICK, "-size", "15x15", "xc:blue", str(self.input / "new.jpg")], check=True)
            self.assertEqual(importer.import_photos(c, self.input, "test")["inserted"], 2)
            self.assertEqual([r[0] for r in c.execute("SELECT id FROM media_items ORDER BY id")], [2, 3])
            self.assertEqual(importer.import_photos(c, self.input, "test")["duplicate"], 2)
            self.assertEqual(c.execute("SELECT last_id FROM media_sequence").fetchone()[0], 3)

    def test_corrupt_interior_is_repaired_and_only_clean_outputs_are_published(self):
        from PIL import Image

        self.analysis.mkdir(parents=True)
        bad = b"\xff\xd8not a jpeg\xff\xd9"
        self.dest.write_bytes(bad)

        def tagged(cmd, **opts):
            Image.new("RGB", (16, 16)).save(cmd[-1], comment=b"private")

        with patch("crumbs.importer.subprocess.run", side_effect=tagged):
            self.assertFalse(importer.make_analysis_image(self.photo, self.dest))
        self.assertEqual(self.dest.read_bytes(), bad)
        self.assertFalse(importer.make_analysis_image(self.dest, self.dest))
        self.assertEqual(self.dest.read_bytes(), bad)
        self.assertTrue(importer.make_analysis_image(self.photo, self.dest))
        self.assertEqual(images.jpeg_status(self.dest, 1024), "ok")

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


class TrackTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "personal.geojson"
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        db.init_schema(self.conn)
        self.now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        self.timestamp = int(self.now.timestamp()) * 1000

    def load(self, *features):
        self.path.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
        return locations.import_wanderings(self.conn, self.path)

    def point(self, xy=None, **properties):
        return {"type": "Feature", "geometry": {"type": "Point", "coordinates": xy or [4, 5]},
                "properties": {"ts": self.timestamp, **properties}}

    def test_replay_and_device_provenance(self):
        first = self.load(self.point(), self.point())
        again = self.load(self.point(), self.point())
        self.assertEqual((first["new_points"], again["new_points"]), (1, 0))
        self.assertEqual(first["import_id"], again["import_id"])
        ref, = self.conn.execute("SELECT source_ref FROM source_imports").fetchone()
        self.assertTrue(ref.startswith("sha256:"))
        current.record(self.conn, 5, 4, now=self.now)
        latest = current.latest(self.conn, self.now)
        assert latest is not None
        self.assertEqual(latest["age_s"], 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM location_records").fetchone()[0], 2)
        self.assertEqual(len(locations._track(self.conn)), 1)
        with patch("crumbs.tz.zone_at", return_value="UTC"):
            self.assertEqual(len(home.observations(self.conn)), 1)

    def test_invalid_points_never_store_a_partial_track(self):
        for bad in (None, self.point([4, 180]), self.point([float("nan"), 2]),
                    self.point([False, 2]), self.point([1]), self.point(acc=-1),
                    self.point(ts=1 << 64), self.point(ts=1.5), self.point(ts=None),
                    {**self.point(), "properties": {}}, {**self.point(), "type": "LineString"}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "at record 2$"):
                self.load(self.point(), bad)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM source_imports").fetchone()[0], 0)
        self.conn.execute("""CREATE TRIGGER fail_import BEFORE INSERT ON location_records
                          WHEN NEW.lon = 6 BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.load(self.point(), self.point([6, 5]))
        for table in ("source_imports", "location_records"):
            self.assertEqual(self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)


@skipUnless(os.name == "posix", "POSIX mode bits")
class StoreTests(TestCase):
    def test_new_store_is_private_and_existing_permissions_are_preserved(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "new"
        path = root / "store.db"
        conn = db.connect(path)
        try:
            db.init_schema(conn)
            self.assertEqual(root.stat().st_mode & 0o077, 0)
            for store in root.iterdir():
                self.assertEqual(store.stat().st_mode & 0o077, 0)
        finally:
            conn.close()
        root.chmod(0o750)
        path.chmod(0o640)
        db.connect(path).close()
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(root.stat().st_mode & 0o777, 0o750)
