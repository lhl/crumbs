"""Local video observations from generated patterns. No stored camera media."""

import json
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image

from crumbs import db, events, history, importer, pipeline, videos
from crumbs.sources import ledger, removal
from scripts.make_fixture import _video


class ClockTests(TestCase):
    def test_dedicated_time_only_and_precision_preserved(self):
        self.assertEqual(videos._clock("clip.mov", {"CreateDate": "2025:01:02 12:00:00"}),
                         (None, None, None, None, "none"))
        self.assertEqual(videos._clock("clip.mov", {"CreationDate": "2025:01:02 01:00:00.456+05:45"}),
                         ("2025-01-02 01:00:00", "2025-01-01 19:15:00", 345, "second", "video-date"))
        self.assertEqual(videos._clock("2025/03/07/cloud.MP4", {"CreationDate": "0000:00:00 00:00:00"}),
                         ("2025-03-07", None, None, "day", "path-date"))
        self.assertEqual(videos._clock("2024-02-03_12-05-14.MOV", {}),
                         ("2024-02-03 12:05:14", None, None, "second", "filename"))
        self.assertEqual(videos._clock("clip.mov", {"DateTimeOriginal": "2025:02:01 03:44:00"}),
                         ("2025-02-01 03:44:00", None, None, "second", "video-date"))


@skipUnless(all(shutil.which(t) for t in ("ffprobe", "ffmpeg", "exiftool")), "needs video tools")
class VideoTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.c = db.connect(self.root / "test.db")
        self.addCleanup(self.c.close)
        db.init_schema(self.c)
        self.clip = self.root / "omit.MOV"
        _video(self.clip)

    def test_keyframe_offsets_privacy_replay_and_withdrawal(self):
        c = self.c
        original = self.clip.read_bytes()
        pipeline.run(c, inference=False)
        self.assertEqual(importer.import_photos(c, self.root, "still")["scanned"], 0)
        self.assertEqual(videos.import_videos(c, self.clip), {
            "scanned": 1, "inserted": 1, "duplicate": 0, "keyframes": 4, "analysis_failed": 0})
        self.assertEqual(self.clip.read_bytes(), original)
        self.assertEqual(videos.import_videos(c, self.root)["duplicate"], 1)
        self.assertFalse(c.execute("SELECT 1 FROM media_items").fetchone())
        self.assertEqual(pipeline.status(c)["pending"], {"classify": 0, "extract": 0, "embed": 0})
        self.assertEqual(pipeline.run(c, inference=False), {})
        day = events.calendar(c)["days"]
        self.assertEqual(day, [{"key": "2025-03-01", "videos": 1}])
        daily = history.read(c, {"day": ["2025-03-01"]})["events"]
        info, = daily["videos"]
        self.assertFalse(daily["travel"])
        self.assertEqual((info["duration_ms"], info["frames"]), (4000, [0, 1000, 2000, 3000]))
        self.assertEqual(info["captured_local"], "2025-03-01 13:30:00")
        self.assertEqual((info["captured_utc"], info["offset_min"]), ("2025-03-01 04:30:00", 540))
        self.assertTrue(info["geotagged"])
        batch, = ledger.read(c, "videos")["items"]
        self.assertEqual((batch["events"], batch["retained"]), (1, {"videos": 1}))
        report = removal.remove(c, batch["id"])
        self.assertEqual(report["effects"]["keyframes"], 4)
        for text in ("omit", "Fictional video", "gps_lat", "digest", "content_hash", "11111111", "asset_key"):
            self.assertNotIn(text, json.dumps([daily, report]))
        for frame, in c.execute("SELECT jpeg FROM video_frames"):
            with Image.open(BytesIO(frame)) as im:
                self.assertEqual(im.size, (240, 160))
                self.assertFalse(im.getexif())
                self.assertFalse(set(im.info).intersection({"exif", "comment", "xmp"}))
        removal.remove(c, batch["id"], report["confirmation"])
        self.assertEqual(events.calendar(c)["days"], [])
        self.assertFalse(c.execute("SELECT 1 FROM video_frames").fetchone())
        self.assertEqual(self.clip.read_bytes(), original)
        self.assertEqual(videos.import_videos(c, self.clip)["inserted"], 1)
        self.assertEqual(c.execute("SELECT id FROM videos").fetchone()[0], 2)
        self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_orientation_without_inventing_time_from_the_header(self):
        movie = self.root / "test.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-display_rotation", "90", "-i", str(self.clip),
                        "-map_metadata", "-1", "-metadata", "creation_time=2025-01-01T00:00:00Z",
                        "-codec", "copy", str(movie)], check=True)
        self.assertEqual(videos.import_videos(self.c, movie)["inserted"], 1)
        row = self.c.execute("SELECT * FROM videos").fetchone()
        self.assertTrue(row["container_created"])
        self.assertIsNone(row["captured_local"])
        self.assertEqual(events.calendar(self.c)["undated"], {"videos": 1})
        for data, in self.c.execute("SELECT jpeg FROM video_frames"):
            with Image.open(BytesIO(data)) as im:
                self.assertEqual(im.size, (160, 240))

    def test_reject_unsupported_inputs_and_keep_valid_siblings(self):
        self.assertRaises(ValueError, videos.import_videos, self.c, self.root / "test.avi")
        linked = self.root / "linked.mov"
        linked.symlink_to(self.clip)
        self.assertRaises(ValueError, videos.import_videos, self.c, linked)
        (self.root / "broken.mp4").write_bytes(b"not video data")
        result = videos.import_videos(self.c, self.root)
        self.assertEqual((result["scanned"], result["inserted"], result["analysis_failed"]), (2, 1, 1))
        self.assertEqual(self.c.execute("SELECT count(*) FROM videos").fetchone()[0], 1)
        with patch("crumbs.videos.shutil.which", return_value=None), self.assertRaises(ValueError):
            videos.import_videos(self.c, self.root)

    def test_no_partial_record_on_failed_or_interrupted_decode(self):
        with patch("crumbs.videos._frames", side_effect=subprocess.TimeoutExpired("omit", 1)):
            result = videos.import_videos(self.c, self.root)
        self.assertEqual(result["analysis_failed"], 1)
        self.assertFalse(self.c.execute("SELECT 1 FROM videos").fetchone())
        self.assertFalse(ledger.read(self.c, "videos")["items"])
