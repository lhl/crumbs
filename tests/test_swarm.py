"""Personal download shape with fabricated Swarm check-ins only."""

from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from crumbs import db, events, foursquare, swarm
from crumbs.sources import ledger, removal
from test_foursquare import checkin


def item(number, **fields):
    return {"id": str(number), "createdAt": "2025-01-01 00:00:00.123456", "timeZoneOffset": 345,
            "venue": {"id": "synthetic", "name": "Synthetic Tea", "url": "omit-url"},
            "lat": 35.0, "lng": 135.0, "hacc": 18, "shout": "omit-text", **fields}


def part(*records):
    return json.dumps({"count": len(records), "items": records}).encode()


def package(files):
    out = BytesIO()
    with ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


class SwarmTests(TestCase):
    def setUp(self):
        self.c = db.connect(Path(":memory:"))
        self.addCleanup(self.c.close)
        db.init_schema(self.c)

    def test_zip_reads_only_numbered_parts_and_compares_without_writes(self):
        files = {"data/checkins2.json": part(item(2), item(3, venue=None, lat=0, lng=0)),
                 "data/photos.json": b"omit", "data/checkins1.json": part(item(1), item(2)),
                 "data/account.json": b"omit", "__MACOSX/checkins1.json": b"omit"}
        data = package(files)
        opened = []
        original = ZipFile.open
        def track(archive, member, *args, **kwargs):
            opened.append(member.filename)
            return original(archive, member, *args, **kwargs)
        with patch.object(ZipFile, "open", track):
            archive = swarm.read(data)
        self.assertEqual(opened, ["data/checkins1.json", "data/checkins2.json"])
        self.assertNotIn("omit", repr(archive))
        self.assertEqual(archive.records["1"].checked_utc, "2025-01-01 00:00:00.123456")
        self.assertIsNone(archive.records["3"].latitude)
        foursquare.import_bytes(self.c, json.dumps([checkin(1), checkin(2, "New Name"), checkin(4)]))
        changes = self.c.total_changes
        report = swarm.compare(self.c, archive)
        self.assertEqual(self.c.total_changes, changes)
        self.assertEqual((report["parts"], report["read"], report["distinct"], report["duplicates"]), (2, 4, 3, 1))
        self.assertEqual((report["shared"], report["missing_locally"], report["only_local"]), (2, 1, 1))
        self.assertEqual(report["shared_differences"], {"utc_second": 0, "offset": 0, "venue_id": 0, "venue_name": 1})
        self.assertEqual((report["with_position"], report["without_venue"]), (2, 1))
        self.assertNotIn("Synthetic Tea", json.dumps(report))

    def test_file_folder_and_zip_agree(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data = part(item(1, createdAt="2025-01-01 00:00:00", venue=None, timeZoneOffset=None))
        (folder / "checkins1.json").write_bytes(data)
        (folder / "notes.json").write_text("ignore me")
        (folder / "export.zip").write_bytes(package({"checkins1.json": data}))
        for source in (folder, folder / "checkins1.json", folder / "export.zip"):
            self.assertEqual(swarm.read(source), swarm.read(data))
        self.assertEqual(swarm.compare(self.c, swarm.read(folder))["without_offset"], 1)
        (folder / "checkins3.json").write_bytes(data)
        with self.assertRaises(ValueError):
            swarm.read(folder)

    def test_download_backfills_only_missing_ids_and_live_edits_still_win(self):
        c = self.c
        with patch.object(foursquare, "access_token", return_value="synthetic"):
            foursquare.sync(c, fetch=lambda *_: ([checkin(1, "Current Tea")], 1))
        sync = dict(c.execute("SELECT * FROM sync_state").fetchone())
        older = item(1, venue={"name": "Former Tea", "id": "previous"})
        text = item(2, venue=None, createdAt="2025-01-01 18:14:59.999999")
        report = swarm.import_download(c, part(older, text))
        self.assertEqual((report["new"], report["historical"], report["positions"]), (1, 1, 2))
        self.assertEqual(dict(c.execute("SELECT * FROM sync_state").fetchone()), sync)
        self.assertEqual(c.execute("SELECT venue_name FROM checkins WHERE external_id='1'").fetchone()[0], "Current Tea")
        r = c.execute("""SELECT c.lat, c.lon, c.checked_utc, s.lat, s.lon, s.accuracy_m, s.precise_utc
                         FROM checkins c JOIN swarm_details s ON s.observation_id=c.id""").fetchone()
        self.assertEqual(tuple(r), (None, None, "2025-01-01 18:14:59", 35, 135, 18, "2025-01-01 18:14:59.999999"))
        self.assertEqual(len(events.on_day(c, "2025-01-01")["checkins"]), 2)
        self.assertEqual(swarm.import_download(c, part(text, older))["positions"], 0)
        self.assertEqual(len(ledger.read(c)["items"]), 2)
        self.assertEqual(ledger.read(c)["items"][0]["title"], "Swarm personal download")
        overlap = swarm.import_download(c, part(text, item(3)))
        self.assertEqual((overlap["new"], overlap["historical"]), (1, 0))
        with patch.object(foursquare, "access_token", return_value="synthetic"):
            changed = foursquare.sync(c, fetch=lambda *_: ([checkin(2, "New Tea"), checkin(1, "Current Tea")], 2))
        self.assertEqual(changed["changed"], 1)
        self.assertEqual(c.execute("SELECT venue_name FROM checkins WHERE external_id='2'").fetchone()[0], "New Tea")
        self.assertEqual(swarm.import_download(c, part(text))["historical"], 0)
        self.assertNotIn("omit", " ".join(c.iterdump()))
        self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_removal_and_explicit_reimport_of_formerly_historical_id(self):
        c = self.c
        foursquare.import_bytes(c, json.dumps([checkin(1)]))
        data = part(item(1))
        self.assertEqual(swarm.import_download(c, data)["historical"], 1)
        removal.remove(c, 1, removal.remove(c, 1)["confirmation"])
        self.assertFalse(c.execute("SELECT 1 FROM checkins").fetchone())
        self.assertEqual(swarm.import_download(c, data)["new"], 1)
        for batch in (2, 3):
            plan = removal.remove(c, batch)
            self.assertEqual(plan["effects"]["swarm_details"], 1)
            removal.remove(c, batch, plan["confirmation"])
        self.assertFalse(c.execute("SELECT 1 FROM swarm_details").fetchone())
        self.assertFalse(c.execute("SELECT 1 FROM checkin_observations").fetchone())

    def test_late_detail_error_rolls_back_every_record(self):
        self.c.execute("""CREATE TRIGGER fail_last BEFORE INSERT ON swarm_details WHEN new.observation_id=2
                          BEGIN SELECT RAISE(ABORT, 'interruption'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            swarm.import_download(self.c, part(item(1), item(2)))
        for table in ("swarm_details", "source_imports", "checkin_observations"):
            self.assertFalse(self.c.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_invalid_or_conflicting_data_is_not_a_partial_comparison(self):
        data = part(item(1))
        for raw in (b"PKbad", b"malformed", b"[]", b'{"items":{},"count":1}', part(checkin(1)),
                    part(item(1), item(1, timeZoneOffset=0)), package({"photos.json": data}),
                    package({"checkins1.json": data, "checkins3.json": data}),
                    package({"checkins1.json": data, "copy/checkins2.json": data}),
                    package({"checkins1.json": data, "CHECKINS1.JSON": data}),
                    package({"../checkins1.json": data}), package({"checkins1.json": data, "checkins2.json": b"bad"})):
            with self.assertRaises(ValueError):
                swarm.read(raw)
        for fields in ({"id": ""}, {"venue": []}, {"createdAt": "2025-02-29 12:00:00"},
                       {"createdAt": "2025-01-01"}, {"timeZoneOffset": False}, {"lat": 91},
                       {"lng": float("nan")}, {"hacc": -2}):
            with self.assertRaises(ValueError):
                swarm.read(part(item(1, **fields)))
        with patch.object(swarm, "MAX_TOTAL", len(data)):
            with self.assertRaises(ValueError):
                swarm.read(package({"checkins1.json": data, "checkins2.json": data}))
        with patch.object(swarm, "MAX_PART", len(data) - 1):
            with self.assertRaises(ValueError):
                swarm.read(package({"checkins1.json": data}))
