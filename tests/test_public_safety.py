"""No credential values or example personal data required."""
import json
from unittest import TestCase
from unittest.mock import patch

from scripts import check_staged_safety as guard


class SafetyTests(TestCase):
    def test_credentials_calendars_databases_and_journals(self):
        for path in ("legacy.creds", "nested/private.ICS", "calendar.ical", "archive.db", "x.sqlite3-shm",
                     "x.sqlite-wal", "x.db-journal", "data/.env.example", "非公開.ics", "raw.DNG",
                     "message.eml", "mail.MBOX", "nested/crumbs-snapshot.json",
                     "region.osm", "area.osm.pbf", "region.PARQUET", "any/crumbs-cells.csv",
                     "local/.crumbs-slice-123/tmp.file",
                     "other/crumbs-20250101T012345Z-test/analysis/test.jpg",
                     ".crumbs-restore-test/analysis/test.jpg", "recovered/analysis/" + "a"*64 + ".jpg"):
            self.assertTrue(guard.path_violation(path))
        for path in ("docs/calendar.md", ".env.example", "tests/test_public_safety.py"):
            self.assertIsNone(guard.path_violation(path))

    def test_renamed_inputs_and_unquoted_assignments(self):
        for raw in (b"Date,Airline,Flight,From,To," + b"Gate Departure (Scheduled)\n",
                    '\ufeff"From","To","Flight Flighty ID"'.encode(),
                    b"SQLite format 3\0", b"PAR1\x00PAR1", b"BEGIN:" + b"VCALENDAR\r\n", b"SHISA_API_KEY=" + b"x" * 20,
                    b"export FOURSQUARE_ACCESS_TOKEN=" + b"y" * 20):
            with patch.object(guard, "index_blob", return_value=raw):
                errors = guard.check(["other.txt"], True)
                self.assertTrue(errors)
                self.assertNotIn("x" * 20, str(errors))

    def test_preserve_unquoted_path_bytes(self):
        with patch.object(guard.subprocess, "run") as cmd:
            cmd.return_value.returncode = 0
            cmd.return_value.stdout = "予定表.ics\0space and\nnewline.md\0".encode()
            self.assertEqual(guard.staged_paths(), ["予定表.ics", "space and\nnewline.md"])
            self.assertIn("-z", cmd.call_args.args[0])

    def test_renamed_credentials_logs_and_checkins(self):
        dummy = "z" * 32
        for raw in (
            json.dumps({"token": dummy}),
            json.dumps({"provider": {"access_token": dummy}}),
            "request?offset=0&oauth_token=" + dummy,
            "Authorization: Bearer " + dummy,
            "CRUMBS_AGENT_TOKEN=" + dummy,
            "a" * 1100000 + "\nCRUMBS_API_TOKEN=" + dummy,
            json.dumps({"response": {"checkins": {"items": [{"id": dummy, "createdAt": 1, "venue": {}}]}}}),
            json.dumps([{"type": "Feature", "properties": {"ts": 1}, "geometry": {}}]),
            json.dumps({"semanticSegments": [], "userLocationProfile": {}}),
            json.dumps({"timelineObjects": [{"placeVisit": {}}]}),
            json.dumps([{"startTime": "", "endTime": "", "visit": {}}]),
            json.dumps({"locations": [{"latitudeE7": 1, "longitudeE7": 2}]}),
        ):
            with patch.object(guard, "index_blob", return_value=raw.encode()):
                errors = guard.check(["other.txt"], True)
                self.assertTrue(errors)
                self.assertNotIn(dummy, str(errors))

    def test_raw_camera_metadata_and_stripped_images(self):
        for raw in (b"\xff\xd8\xff\xe1\x00\x08Exif\0\0", b"\x89PNG\r\n\x1a\n\0\0\0\0eXIf",
                    b"RIFF\0\0\0\0WEBPEXIF", b"\0\0\0\x18ftypheicExif",
                    b"\0\0\0\x18ftypqt  com.apple.quicktime.content.identifier",
                    b"\0\0\0\x18ftypmp42\xa9xyz"):
            with patch.object(guard, "index_blob", return_value=raw):
                self.assertTrue(guard.check(["renamed.bin"], True))
        for raw in (b"\xff\xd8\xff\xe0\0\x10JFIF\0", b'{"id":"fixture","createdAt":1}',
                    b"Authorization: Bearer $CRUMBS_AGENT_TOKEN", b"FOURSQUARE_ACCESS_TOKEN=\n"):
            with patch.object(guard, "index_blob", return_value=raw):
                self.assertFalse(guard.check(["safe"], True))
