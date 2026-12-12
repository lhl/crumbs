"""No credential values or example personal data required."""
from unittest import TestCase
from unittest.mock import patch

from scripts import check_staged_safety as guard


class SafetyTests(TestCase):
    def test_credentials_calendars_databases_and_journals(self):
        for path in ("legacy.creds", "nested/private.ICS", "calendar.ical", "archive.db", "x.sqlite3-shm",
                     "x.sqlite-wal", "x.db-journal", "data/.env.example", "非公開.ics"):
            self.assertTrue(guard.path_violation(path))
        for path in ("docs/calendar.md", ".env.example", "tests/test_public_safety.py"):
            self.assertIsNone(guard.path_violation(path))

    def test_renamed_inputs_and_unquoted_assignments(self):
        for raw in (b"Date,Airline,Flight,From,To," + b"Gate Departure (Scheduled)\n",
                    '\ufeff"From","To","Flight Flighty ID"'.encode(),
                    b"SQLite format 3\0", b"BEGIN:" + b"VCALENDAR\r\n", b"SHISA_API_KEY=" + b"x" * 20,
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
