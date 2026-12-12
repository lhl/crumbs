"""Synthetic owner check-ins. No live API calls or legacy code dependencies."""
from email.message import Message
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from crumbs import db, foursquare as fs


def checkin(uid, name="Synthetic Tea"):
    return {"id": str(uid), "createdAt": 1735689600, "timeZoneOffset": 345,
            "venue": {"id": "synthetic", "name": name, "location": {"lat": 35, "lng": 135},
                      "categories": [{"name": "Cafe", "primary": True}]}}


class CheckinTests(TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        db.init_schema(self.c)
        self.addCleanup(self.c.close)
        env = patch.dict(os.environ, {fs.TOKEN: "synthetic"})
        env.start()
        self.addCleanup(env.stop)

    def _coverage(self):
        info = fs.coverage(self.c)
        assert info is not None
        return info

    def test_pages_replay_edits_and_incomplete_run(self):
        def first(token, offset):
            if offset:
                raise ValueError("outage")
            return [checkin(3), checkin(2)], 3

        with self.assertRaisesRegex(ValueError, "outage"):
            fs.sync(self.c, fetch=first)
        self.assertIsNone(self.c.execute("SELECT * FROM sync_state").fetchone())
        pages = [[checkin(3), checkin(2)], [checkin(1)]]

        def fetch(token, offset):
            return pages[offset // 2], 3

        self.assertEqual(fs.sync(self.c, fetch=fetch), {"pages": 2, "read": 3, "new": 1, "changed": 0})
        self.assertEqual(fs.sync(self.c, fetch=fetch), {"pages": 1, "read": 2, "new": 0, "changed": 0})
        pages[1] = [checkin(1, "A new name")]
        self.assertEqual(fs.sync(self.c, full=True, fetch=fetch)["changed"], 1)
        self.assertEqual(self.c.execute("SELECT count(*) FROM checkin_observations").fetchone()[0], 4)
        row = self.c.execute("SELECT * FROM checkins WHERE external_id='1'").fetchone()
        self.assertEqual((row["checked_utc"], row["offset_min"]), ("2025-01-01 00:00:00", 345))
        self.assertEqual((row["venue_name"], row["category"]), ("A new name", "Cafe"))

    def test_missing_venue_and_offline_replay(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "checkins.json"
            path.write_text(json.dumps({"response": {"checkins": {"items": [{"id": "x", "createdAt": 0}]}}}))
            self.assertEqual(fs.import_file(self.c, path)["new"], 1)
            self.assertEqual(fs.import_file(self.c, path)["new"], 0)
            row = self.c.execute("SELECT * FROM checkins").fetchone()
            self.assertIsNone(row["venue_id"])
            self.assertIsNone(row["lat"])
            self.assertIsNone(row["offset_min"])
            path.write_text(json.dumps([checkin(2), {"id": "missing-time"}]))
            with self.assertRaises(ValueError):
                fs.import_file(self.c, path)
            self.assertEqual(self.c.execute("SELECT count(*) FROM checkins").fetchone()[0], 1)

    def test_exports_do_not_roll_back_edits_even_after_reordering_or_overlap(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "file.json"
        path.write_text(json.dumps([checkin(1), checkin(2)]))
        self.assertEqual(fs.import_file(self.c, path)["new"], 2)
        fs.sync(self.c, fetch=lambda *_: ([checkin(1, "Edited")], 1))
        path.write_text(json.dumps([checkin(2), checkin(1) | {"shout": "omit"}], indent=2))
        self.assertEqual(fs.import_file(self.c, path)["changed"], 0)
        self.assertEqual(self.c.execute("SELECT count(*) FROM source_imports").fetchone()[0], 2)
        path.write_text(json.dumps([checkin(1), checkin(3)]))
        self.assertEqual(fs.import_file(self.c, path), {"read": 2, "changed": 0, "new": 1})
        self.assertEqual(self.c.execute("SELECT venue_name FROM checkins WHERE external_id='1'").fetchone()[0], "Edited")
        path.write_text(json.dumps([checkin(1), checkin(1, "Conflicting")]))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            fs.import_file(self.c, path)
        self.assertEqual(fs.sync(self.c, fetch=lambda *_: ([checkin(1)], 1))["changed"], 1)

    def test_historical_import_keeps_current_ids_cursors_and_derived_links(self):
        c = self.c
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "earlier.json"
        now = checkin(1, "Current Inn")
        old = checkin(1, "Former Inn")
        fs.sync(c, fetch=lambda *_: ([now], 1))
        current = tuple(c.execute("SELECT * FROM checkins").fetchone())
        cursor = tuple(c.execute("SELECT * FROM sync_state").fetchone())

        def revision():
            return c.execute("SELECT revision FROM revisions WHERE dataset='checkin_observations'").fetchone()[0]

        before = revision()
        path.write_text(json.dumps([old]))
        imported = fs.import_file(c, path, historical=True)
        self.assertEqual(imported, {"read": 1, "new": 0, "changed": 0, "historical": 1})
        self.assertEqual(fs.import_file(c, path, historical=True)["historical"], 0)
        self.assertEqual(tuple(c.execute("SELECT * FROM checkins").fetchone()), current)
        self.assertEqual(tuple(c.execute("SELECT * FROM sync_state").fetchone()), cursor)
        self.assertEqual(revision(), before)
        self.assertEqual(fs.sync(c, fetch=lambda *_: ([now], 1))["changed"], 0)
        self.assertEqual(revision(), before)
        path.write_text(json.dumps([old, checkin(2)]))
        self.assertEqual(fs.import_file(c, path, historical=True),
                         {"read": 2, "new": 1, "changed": 0, "historical": 0})
        self.assertEqual(revision(), before + 1)
        self.assertEqual(c.execute("SELECT count(*) FROM checkins").fetchone()[0], 2)
        self.assertEqual(c.execute("SELECT count(*) FROM checkin_observations").fetchone()[0], 3)
        self.assertEqual(fs.sync(c, fetch=lambda *_: ([old], 1))["changed"], 1)
        self.assertEqual(c.execute("SELECT venue_name FROM checkins WHERE external_id='1'").fetchone()[0], "Former Inn")

    def test_late_writer_cannot_replace_the_newer_completion_marker(self):
        def interrupted(*_):
            fs.sync(self.c, fetch=lambda *_: ([checkin(3), checkin(2)], 2))

        with self.assertRaisesRegex(ValueError, "Another Foursquare"):
            fs.sync(self.c, fetch=lambda *_: ([checkin(2)], 1), progress=interrupted)
        self.assertEqual(self.c.execute("SELECT newest_id FROM sync_state").fetchone()[0], "3")
        self.assertEqual(self._coverage()["latest_reported"], 2)
        self.assertEqual(self._coverage()["last_full"]["readable"], 2)

    def test_unchanged_sync_updates_coverage_and_runs_without_empty_imports(self):
        from crumbs.sources import ledger

        with patch.object(fs, "page", return_value=([checkin(2)], 1)):
            fs.record_sync(self.c)
            first = ledger.read(self.c)
            self.assertEqual(len(first["items"]), 1)
            self.assertEqual(fs.record_sync(self.c, full=True)["new"], 0)
        with patch.object(fs, "page", return_value=([checkin(2)], 3)):
            self.assertEqual(fs.record_sync(self.c)["changed"], 0)
        self.assertEqual(self._coverage()["latest_reported"], 3)
        self.assertEqual(self._coverage()["last_full"]["reported"], 1)
        self.assertEqual(ledger.read(self.c), first)
        self.assertEqual(self.c.execute(
            "SELECT count(*) FROM runs WHERE stage='sync-foursquare' AND status='ok'").fetchone()[0], 3)

    def test_live_batch_begins_at_first_change_and_spans_later_pages(self):
        from crumbs.sources import ledger

        fs.sync(self.c, fetch=lambda *_: ([checkin(3), checkin(2)], 2))
        pages = [[checkin(3)], [checkin(2, "Updated")], [checkin(1)]]

        def fetch(token, offset):
            self.assertFalse(self.c.in_transaction)
            self.assertEqual(len(ledger.read(self.c)["items"]), 1 if offset < 2 else 2)
            return pages[offset], 3

        self.assertEqual(fs.sync(self.c, full=True, fetch=fetch),
                         {"pages": 3, "read": 3, "new": 1, "changed": 1})
        self.assertEqual([b["retained"]["checkin_versions"] for b in ledger.read(self.c)["items"]], [2, 2])

    def test_no_change_sync_still_prevents_a_stale_write(self):
        fs.sync(self.c, fetch=lambda *_: ([checkin(2)], 1))

        def late_page(*_):
            fs.sync(self.c, fetch=lambda *_: ([checkin(2)], 4))
            return [checkin(2, "Stale name")], 1

        with self.assertRaisesRegex(ValueError, "Another Foursquare"):
            fs.sync(self.c, fetch=late_page)
        self.assertEqual(self._coverage()["latest_reported"], 4)
        self.assertEqual(self.c.execute("SELECT venue_name FROM checkins").fetchone()[0], "Synthetic Tea")
        self.assertEqual(self.c.execute("SELECT count(*) FROM source_imports").fetchone()[0], 1)

    def test_empty_history_requires_an_explicit_zero(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            fs.sync(self.c, fetch=lambda *_: ([], None))
        self.assertIsNone(fs.coverage(self.c))
        fs.sync(self.c, fetch=lambda *_: ([], 0))
        self.assertFalse(self.c.execute("SELECT 1 FROM source_imports").fetchone())
        info = self._coverage()
        self.assertEqual((info["latest_reported"], info["last_full"]["readable"]), (0, 0))
        self.assertEqual(fs.sync(self.c, fetch=lambda *_: ([checkin(2)], 1))["new"], 1)

    def test_unknown_count_repeated_pages_and_http_errors(self):
        with self.assertRaisesRegex(ValueError, "repeated"):
            fs.sync(self.c, fetch=lambda token, offset: ([checkin(4)], None))
        with patch.object(fs.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = HTTPError("synthetic", 429, "synthetic", Message(), None)
            with self.assertRaisesRegex(ValueError, "429") as err:
                fs.page("synthetic", 0)
            self.assertNotIn("synthetic", str(err.exception))
            self.assertIsInstance(opener.call_args.args[0], fs._NoRedirect)

    def test_incremental_boundary_passed_after_multiple_pages(self):
        fs.sync(self.c, fetch=lambda token, offset: ([checkin(3)], 1))
        pages = [[checkin(6), checkin(5)], [checkin(4), checkin(3)]]
        out = fs.sync(self.c, fetch=lambda token, offset: (pages[offset // 2], 10))
        self.assertEqual(out, {"pages": 2, "read": 4, "new": 3, "changed": 0})
        self.assertEqual(self.c.execute("SELECT newest_id FROM sync_state").fetchone()[0], "6")

    def test_env_precedence_and_missing_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("FOURSQUARE_ACCESS_TOKEN=fixture\n")
            env.chmod(0o600)
            self.assertEqual(fs.access_token(env), "synthetic")
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(fs.access_token(env), "fixture")
                with self.assertRaisesRegex(ValueError, fs.TOKEN):
                    fs.access_token(Path(tmp) / "missing")

    def test_partial_page_errors_do_not_advance(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            fs.sync(self.c, fetch=lambda token, offset: ([], 5))
        self.assertIsNone(self.c.execute("SELECT * FROM sync_state").fetchone())

    def test_sync_request_paginates_only_the_owner_endpoint(self):
        import io
        from urllib.parse import parse_qs, urlsplit

        body = {"meta": {"code": 200}, "response": {"checkins": {"count": 1, "items": [checkin(1)]}}}
        with patch.object(fs.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(json.dumps(body).encode())
            items, count = fs.page("synthetic", 250)
            url = urlsplit(opener.return_value.open.call_args.args[0])
            self.assertEqual((url.scheme, url.hostname, url.path),
                             ("https", "api.foursquare.com", "/v2/users/self/checkins"))
            self.assertEqual(parse_qs(url.query)["offset"], ["250"])
            self.assertEqual(parse_qs(url.query)["limit"], ["250"])
            self.assertEqual((items, count), ([checkin(1)], 1))

    def test_newest_first_run_never_imports_unrelated_private_fields(self):
        row = checkin(1)
        row.update(shout="omit-message", user={"name": "omit-user"}, photos=[{"id": "omit-photo"}])
        row["venue"]["location"]["address"] = "omit-address"
        fs.sync(self.c, fetch=lambda token, offset: ([row], 1))
        self.assertNotIn("omit-", "\n".join(self.c.iterdump()))

    def test_report_count_mismatch_only_after_short_terminal_page(self):
        def page(token, offset):
            return ([checkin(1)] if not offset else [], 3)

        out = fs.sync(self.c, fetch=page)
        self.assertEqual((out["read"], out["reported_total"], out["reported_but_unavailable"]), (1, 3, 2))
        self.assertEqual(self.c.execute("SELECT newest_id FROM sync_state").fetchone()[0], "1")
        with patch.object(fs, "PAGE_SIZE", 1), self.assertRaisesRegex(ValueError, "Incomplete"):
            fs.sync(self.c, full=True, fetch=page)

    def test_overlapping_pages_use_unique_ids_and_preserve_full_coverage(self):
        self.assertIsNone(fs.coverage(self.c))
        pages = {0: [4, 3], 2: [3, 2], 4: [1], 5: []}
        out = fs.sync(self.c, fetch=lambda _, offset: ([checkin(n) for n in pages[offset]], 5))
        self.assertEqual((out["read"], out["new"], out["reported_but_unavailable"]), (5, 4, 1))
        full = self._coverage()["last_full"]
        self.assertEqual((full["readable"], full["reported"], full["reported_but_unavailable"]), (4, 5, 1))
        self.assertTrue(full["completed_at"])
        fs.sync(self.c, fetch=lambda *_: ([checkin(5), checkin(4)], 6))
        self.assertEqual(self._coverage()["last_full"], full)
        self.assertEqual(self._coverage()["latest_reported"], 6)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            fs.sync(self.c, full=True, fetch=lambda *_: ([], 6))
        self.assertEqual(self._coverage()["last_full"], full)
        fs.sync(self.c, full=True, fetch=lambda *_: ([checkin(6)], 1))
        updated = self._coverage()
        self.assertNotIn("newest_id", updated)
        self.assertEqual(updated["last_full"]["reported_but_unavailable"], 0)
        self.assertEqual(self.c.execute("SELECT count(*) FROM checkins").fetchone()[0], 6)

    def test_conflicting_overlap_stops_before_saving_the_page_or_advancing(self):
        fs.sync(self.c, fetch=lambda *_: ([checkin(1)], 1))
        before = tuple(self.c.execute("SELECT * FROM sync_state").fetchone())
        pages = {0: [checkin(4), checkin(3)], 2: [checkin(2), checkin(3, "omit-name"), checkin(1)]}
        with patch.object(fs, "page", side_effect=lambda _, offset: (pages[offset], 4)), \
                self.assertRaisesRegex(ValueError, "Conflicting versions"):
            fs.record_sync(self.c)
        self.assertEqual(tuple(self.c.execute("SELECT * FROM sync_state").fetchone()), before)
        self.assertEqual(self.c.execute("SELECT count(*) FROM checkin_observations").fetchone()[0], 3)
        self.assertNotIn("omit-name", "\n".join(self.c.iterdump()))
        self.assertEqual(self.c.execute("SELECT status FROM runs").fetchone()[0], "failed")
        pages[2][1] = {**checkin(3), "shout": "ignored change"}
        self.assertEqual(fs.sync(self.c, fetch=lambda _, offset: (pages[offset], 4)),
                         {"pages": 2, "read": 5, "new": 1, "changed": 0})
        self.assertEqual(self.c.execute("SELECT newest_id FROM sync_state").fetchone()[0], "4")

    def test_conflicting_duplicates_and_impossible_totals_fail_before_storage(self):
        for items, total in (([checkin(1), checkin(1, "different")], 1),
                             ([checkin(1)], 0), ([checkin(2), checkin(1)], 1)):
            with self.subTest(total=total), self.assertRaises(ValueError):
                fs.sync(self.c, fetch=lambda *_, page=(items, total): page)
            self.assertIsNone(fs.coverage(self.c))
            self.assertFalse(self.c.execute("SELECT 1 FROM source_imports").fetchone())
        self.assertEqual(fs.sync(self.c, fetch=lambda *_: ([checkin(1), checkin(1)], 1)),
                         {"pages": 1, "read": 2, "new": 1, "changed": 0})

    def test_unknown_count_and_old_cursor_have_no_invented_gap(self):
        self.c.execute("INSERT INTO sync_state(provider,newest_id) VALUES ('foursquare','old')")
        self.c.commit()
        self.assertIsNone(self._coverage()["last_full"])
        fs.sync(self.c, fetch=lambda _, offset: ([] if offset else [checkin(3)], None))
        full = self._coverage()["last_full"]
        self.assertEqual(full["readable"], 1)
        self.assertIsNone(full["reported"])
        self.assertIsNone(full["reported_but_unavailable"])


class LegacyImportTests(TestCase):
    def setUp(self):
        import subprocess

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.enterContext(patch.object(fs, "REPO_ROOT", self.root))
        self.enterContext(patch.dict(os.environ, {fs.TOKEN: ""}))
        self.env = self.root / ".env"
        self.ignore = self.root / ".gitignore"
        self.ignore.write_text(".env\n")
        self.source = self.root / "source.creds"
        self.source.write_text(json.dumps({"token": "synthetic", "id": "omit", "secret": "omit"}))

    def test_only_token_appended_and_replay_preserves_existing_bytes(self):
        self.assertTrue(fs.import_credentials(self.source))
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertEqual(fs.access_token(), "synthetic")
        self.assertNotIn("omit", self.env.read_text())
        self.env.write_bytes(b"# example\r\nANOTHER=keep")
        self.assertTrue(fs.import_credentials(self.source))
        self.assertFalse(fs.import_credentials(self.source))
        self.assertEqual(self.env.read_bytes(), b"# example\r\nANOTHER=keep\nFOURSQUARE_ACCESS_TOKEN=synthetic\n")

    def test_sync_uses_only_unambiguous_private_credentials(self):
        self.env.write_text('export FOURSQUARE_ACCESS_TOKEN="fixture"\n')
        self.env.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            fs.access_token()
        self.env.chmod(0o600)
        self.assertEqual(fs.access_token(), "fixture")
        self.env.write_text("FOURSQUARE_ACCESS_TOKEN=fixture\n" * 2)
        with self.assertRaisesRegex(ValueError, "Expected one"):
            fs.access_token()
        self.env.write_text("FOURSQUARE_ACCESS_TOKEN=omit invalid\n")
        with self.assertRaisesRegex(ValueError, "Invalid") as failure:
            fs.access_token()
        self.assertNotIn("omit", str(failure.exception))
        self.env.unlink()
        self.env.symlink_to(self.source)
        with self.assertRaisesRegex(ValueError, "safely"):
            fs.access_token()
        self.env.unlink()
        self.env.hardlink_to(self.source)
        self.env.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            fs.access_token()

    def test_refuse_overwrite_unsafe_destination_or_malformed_token(self):
        self.ignore.write_text("")
        with self.assertRaisesRegex(ValueError, "ignored"):
            fs.import_credentials(self.source)
        self.assertFalse(self.env.exists())
        self.ignore.write_text(".env\n")
        self.env.symlink_to(self.source)
        with self.assertRaises(OSError):
            fs.import_credentials(self.source)
        self.env.unlink()
        self.env.write_text("export FOURSQUARE_ACCESS_TOKEN=other\n")
        self.env.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            fs.import_credentials(self.source)
        self.env.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "existing"):
            fs.import_credentials(self.source)
        self.assertEqual(fs.access_token(), "other")
        with patch.dict(os.environ, {fs.TOKEN: "other"}), self.assertRaisesRegex(ValueError, "active"):
            fs.import_credentials(self.source)
        for value in ("", None, "a\nANOTHER=bad", "$(echo bad)"):
            self.source.write_text(json.dumps({"token": value}))
            with self.assertRaisesRegex(ValueError, "Invalid"):
                fs.import_credentials(self.source)
        self.assertEqual(self.env.read_text(), "export FOURSQUARE_ACCESS_TOKEN=other\n")
