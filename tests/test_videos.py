"""Local video observations from generated patterns. No stored camera media."""

import hashlib
import json
import os
from io import BytesIO
from pathlib import Path
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image

from crumbs import api, config, db, events, history, importer, originals, photo_search, pipeline, videos
from crumbs.sources import ledger, removal
from scripts.make_fixture import _video
from test_netguard import _Server


def still(path, color="red", tag="11111111-1111-1111-1111-111111111111"):
    """Synthetic Apple maker note with one ASCII content identifier field."""
    data = tag.encode() + b"\0"
    record = struct.pack(">HHHII", 1, 0x11, 2, len(data), 32)
    exif = Image.Exif()
    exif[271] = "Apple"
    exif[34665] = {37500: b"Apple iOS\0\0\1MM" + record + b"\0"*4 + data}
    Image.new("RGB", (80, 120), color).save(path, exif=exif)


class ClockTests(TestCase):
    def test_archive_local_identifier_keys(self):
        tag = "22223333-4444-5555-6666-77778888abcd"
        for value in (None, 0, "", "0", "00000000-0000-0000-0000-000000000000", tag[:-1], tag + " "):
            self.assertIsNone(originals.asset_key(b"a", value))
        self.assertEqual(originals.asset_key(b"a", tag), originals.asset_key(b"a", tag.upper()))
        self.assertNotEqual(originals.asset_key(b"a", tag), originals.asset_key(b"b", tag))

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
        self.photos = self.root / "photos"
        self.photos.mkdir()
        self.enterContext(patch.object(config, "ANALYSIS_DIR", self.root / "analysis"))

    def test_live_photo_requires_exact_unique_ids_on_both_sides(self):
        c = self.c
        search = photo_search.PhotoSearch()
        still(self.photos / "omit.jpg", tag="22222222-2222-2222-2222-222222222222")
        importer.import_photos(c, self.photos, "test")
        videos.import_videos(c, self.clip)
        self.assertNotIn("paired_photo", videos.summaries(c, [1])[0])
        self.assertNotIn("paired_videos", search.read(c, {})["items"][0])
        still(self.photos / "different.jpg")
        importer.import_photos(c, self.photos, "test")
        clip, = videos.summaries(c, [1])
        self.assertEqual(clip["paired_photo"]["media_id"], 2)
        self.assertIsNone(clip["paired_photo"]["captured_local"])
        self.assertNotIn("11111111", json.dumps(clip))
        self.assertFalse(any("11111111-1111-" in line for line in c.iterdump()))
        self.assertEqual(search.read(c, {})["items"][0]["paired_videos"], [clip])
        self.assertEqual(events.on_day(c, "2025-03-01")["videos"], [clip])
        still(self.photos / "copy.jpg", "blue")
        importer.import_photos(c, self.photos, "test")
        self.assertTrue(videos.summaries(c, [1])[0]["ambiguous_pair"])
        self.assertNotIn("paired_photo", videos.summaries(c, [1])[0])
        for item in search.read(c, {})["items"]:
            self.assertNotIn("paired_videos", item)
        report = removal.remove(c, 4)
        self.assertEqual(report["effects"]["photo_outputs"]["photo_asset_keys"], 1)
        removal.remove(c, 4, report["confirmation"])
        self.assertEqual(videos.summaries(c, [1])[0]["paired_photo"]["media_id"], 2)
        other = self.root / "other.mov"
        shutil.copyfile(self.clip, other)
        subprocess.run(["exiftool", "-overwrite_original", "-Title=Other", str(other)], capture_output=True, check=True)
        videos.import_videos(c, other)
        self.assertTrue(all(item["ambiguous_pair"] for item in videos.summaries(c, [1, 2])))
        report = removal.remove(c, 5)
        removal.remove(c, 5, report["confirmation"])
        self.assertEqual(removal.remove(c, 3)["effects"]["live_photo_pairs"], 1)
        report = removal.remove(c, 2)
        self.assertEqual(report["effects"]["live_photo_pairs"], 1)
        removal.remove(c, 2, report["confirmation"])
        self.assertNotIn("paired_videos", search.read(c, {})["items"][0])
        self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())

    def test_index_existing_stills_only_from_verified_originals(self):
        c = self.c
        videos.import_videos(c, self.clip)
        photo = self.photos / "still.jpg"
        still(photo)
        with patch.object(importer, "read_exif", return_value={}):
            importer.import_photos(c, self.photos, "test")
        self.assertNotIn("paired_photo", videos.summaries(c, [1])[0])
        new = self.root / "new"
        new.mkdir()
        photo.rename(new / "moved.jpg")
        still(photo, "blue")
        result = importer.index_live_photos(c)
        self.assertEqual(result["unavailable"], 1)
        self.assertEqual(result["added"], 0)
        self.assertEqual(originals.relink(c, new)["linked"], 1)
        self.assertEqual(importer.index_live_photos(c), {
            "checked": 1, "verified": 1, "unavailable": 0, "added": 1, "paired": 1})
        self.assertEqual(importer.index_live_photos(c)["checked"], 0)
        self.assertEqual(importer.import_photos(c, new, "test")["duplicate"], 1)
        self.assertEqual(videos.summaries(c, [1])[0]["paired_photo"]["media_id"], 1)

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
        videos.import_videos(self.c, self.clip)
        page = videos.page(self.c, {"scope": ["undated"]})
        self.assertEqual([v["id"] for v in page["items"]], [1])
        self.assertEqual(videos.page(self.c, {})["items"][0]["id"], 2)
        self.assertEqual(videos.page(self.c, {"offset": ["1"]})["items"], page["items"])
        for data, in self.c.execute("SELECT jpeg FROM video_frames WHERE video_id=1"):
            with Image.open(BytesIO(data)) as im:
                self.assertEqual(im.size, (160, 240))

    def test_frame_requires_owner_and_intact_stripped_jpeg(self):
        videos.import_videos(self.c, self.clip)
        self.clip.unlink()
        with patch.dict(os.environ, CRUMBS_API_TOKEN="owner", CRUMBS_AGENT_TOKEN="agent"):
            srv = _Server(api.create_app(db.ThreadLocalConnection(self.root / "test.db")))
        self.addCleanup(srv.close)

        def get(path="", role="owner"):
            headers = {"Authorization": f"Bearer {role}"} if role else {}
            return srv.request("GET", "/v1/videos" + path, headers=headers)

        path = "/1/frames/0"
        for suffix in ("", path):
            self.assertEqual(get(suffix, None)[0].status, 401)
            self.assertEqual(get(suffix, "agent")[0].status, 403)
            self.assertEqual(get(suffix + "?tier=0")[0].status, 403)
        for suffix in ("?scope=other", "?offset=-1", "?offset=1&offset=2", "?path=omit", "/1/frames/-1"):
            self.assertEqual(get(suffix)[0].status, 400)
        for suffix in ("/1/frames/1", "/2/frames/0", "/1"):
            self.assertEqual(get(suffix)[0].status, 404)
        resp, data = get()
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(data), videos.page(self.c, {}))
        for private in (b"omit", b"gps_lat", b"digest", b"asset_key", b"source_path", b"jpeg"):
            self.assertNotIn(private, data)
        resp, image = get(path)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertEqual(resp.getheader("Content-Type"), "image/jpeg")
        self.assertEqual(image, self.c.execute("SELECT jpeg FROM video_frames WHERE at_ms=0").fetchone()[0])
        bad = BytesIO()
        Image.new("RGB", (16, 16)).save(bad, format="JPEG", exif=b"Exif\x00\x00private")
        for data, signed in ((image, False), (b"broken", True), (bad.getvalue(), True)):
            with self.c:
                digest = hashlib.sha256(data).hexdigest() if signed else "0"*64
                self.c.execute("UPDATE video_frames SET jpeg=?,digest=? WHERE at_ms=0", (data, digest))
            self.assertEqual(get(path)[0].status, 404)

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
