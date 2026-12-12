"""Transactional import previews against synthetic data only."""

import json
import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from crumbs import db, foursquare
from crumbs.sources import files
from test_calendars import meeting
from test_flighty import flight, write_csv
from test_foursquare import checkin
from test_google_timeline import example as google_export
from test_itinerary import calendar, event
from test_swarm import item, package, part


def example_files(root):
    path = root / "flight.csv"
    write_csv(path, flight())
    point = {"type": "Feature", "properties": {"ts": 1735689600000},
             "geometry": {"type": "Point", "coordinates": [135, 35]}}
    return {"calendar": calendar(meeting("a", "omit title")).encode(), "google-timeline": google_export(),
            "tripit": calendar(event("a", "Check-in: omit hotel")).encode(),
            "flighty": path.read_bytes(),
            "wanderings": json.dumps({"type": "FeatureCollection", "features": [point, point]}).encode(),
            "foursquare": json.dumps([checkin(1, "omit current")]).encode(),
            "foursquare-history": json.dumps([checkin(1, "omit earlier")]).encode(),
            "swarm": part(item(2))}


class FilePreviewTests(TestCase):
    def store(self):
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        db.init_schema(c)
        self.addCleanup(c.close)
        return c

    def setUp(self):
        self.c = self.store()
        self.data = example_files(Path(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("network lookup")))

    def test_no_writes_until_confirmed_and_no_private_fields(self):
        self.assertEqual(set(self.data), set(files.FORMATS))
        for source, data in self.data.items():
            with self.subTest(source=source):
                before = list(self.c.iterdump())
                preview = files.import_file(self.c, source, data)
                self.assertEqual(list(self.c.iterdump()), before)
                self.assertFalse(self.c.in_transaction)
                self.assertEqual(preview["state"], "preview")
                self.assertNotIn("omit", json.dumps(preview))
                self.assertEqual(preview["writes"], 1)
                self.assertEqual(preview["first_day"], preview["last_day"])
                self.assertEqual(preview["undated"], 0)
                day = "2025-01-01" if source.startswith("foursquare") or source in ("wanderings", "swarm") else "2025-06-01"
                self.assertEqual(preview["first_day"], day)
                code = preview.pop("confirm")
                saved = files.import_file(self.c, source, data, code)
                self.assertEqual(saved, {**preview, "state": "saved"})
                again = files.import_file(self.c, source, data)
                self.assertEqual((again["writes"], again["confirm"]), (0, None))
                with self.assertRaises(files.StalePreview):
                    files.import_file(self.c, source, data, code)
        self.assertEqual(self.c.execute("SELECT venue_name FROM checkins").fetchone()[0], "omit current")
        self.assertEqual(self.c.execute("SELECT sum(historical) FROM checkin_observations").fetchone()[0], 1)

    def test_swarm_preview_tracks_live_source_and_refuses_account_zip(self):
        raw = part(item(1))
        with self.assertRaises(ValueError):
            files.import_file(self.c, "swarm", package({"checkins1.json": raw}))
        before = files.import_file(self.c, "swarm", raw)
        self.assertEqual(before["stats"]["new"], 1)
        foursquare.import_bytes(self.c, self.data["foursquare"])
        with self.assertRaises(files.StalePreview):
            files.import_file(self.c, "swarm", raw, before["confirm"])
        after = files.import_file(self.c, "swarm", raw)
        self.assertEqual((after["stats"]["new"], after["stats"]["historical"]), (0, 1))
        self.assertIsNone(self.c.execute("SELECT 1 FROM swarm_details").fetchone())

    def test_reject_changed_bytes_reader_other_store_and_intervening_sync(self):
        data = self.data["foursquare"]
        key = files.import_file(self.c, "foursquare", data)["confirm"]
        other = self.store()
        for conn, source, raw in [(other, "foursquare", data), (self.c, "foursquare", data + b" "),
                                  (self.c, "foursquare-history", data)]:
            with self.assertRaises(files.StalePreview):
                files.import_file(conn, source, raw, key)
            self.assertEqual(conn.execute("SELECT count(*) FROM source_imports").fetchone()[0], 0)
        with patch.object(foursquare, "access_token", return_value="synthetic"):
            foursquare.sync(self.c, fetch=lambda *_: ([checkin(2)], 1))
        with self.assertRaises(files.StalePreview):
            files.import_file(self.c, "foursquare", data, key)
        self.assertEqual(self.c.execute("SELECT count(*) FROM checkins").fetchone()[0], 1)
        self.assertNotEqual(key, files.import_file(self.c, "foursquare", data)["confirm"])

    def test_conflict_after_valid_first_row_rolls_back_and_does_not_touch_existing_work(self):
        data = calendar(meeting("x", "omit one"), meeting("x", "omit two")).encode()
        with self.assertRaises(ValueError):
            files.import_file(self.c, "calendar", data)
        self.assertEqual(self.c.execute("SELECT count(*) FROM source_imports").fetchone()[0], 0)
        self.c.execute("BEGIN")
        with self.assertRaises(ValueError):
            files.import_file(self.c, "foursquare", self.data["foursquare"])
        self.assertTrue(self.c.in_transaction)
        self.c.rollback()

    def test_private_calendar_count_includes_cancellations_without_dates(self):
        cancellation = ("BEGIN:VEVENT\nUID:new@calendar.invalid\nDTSTAMP:20250502T000000Z\n"
                        "STATUS:CANCELLED\nEND:VEVENT\n")
        series = meeting("series", "omit", extra="RRULE:FREQ=WEEKLY\n")
        report = files.import_file(self.c, "calendar", calendar(cancellation, series).encode())
        self.assertEqual(report["stats"]["skipped_recurring"], 1)
        self.assertEqual(report["undated"], 1)
        self.assertIsNone(report["first_day"])
