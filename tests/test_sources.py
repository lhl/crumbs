"""Exercise every source adapter through the same CLI that owners use."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from crumbs import cli, config, db, images, sources
from test_flighty import flight, write_csv
from test_foursquare import checkin
from test_itinerary import calendar, event


class SourceTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "store.db"
        self.enterContext(patch.object(config, "DB_PATH", self.db))
        self.enterContext(patch.object(config, "ANALYSIS_DIR", self.root / "analysis"))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("network lookup")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network connection")))

    def invoke(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(list(map(str, args))), 0)
        return out.getvalue()

    def test_confirm_file_import(self):
        path = self.root / "omit.json"
        path.write_text(json.dumps([checkin(1, "omit")]))
        preview = json.loads(self.invoke("import-file", "foursquare", path))
        self.assertEqual(preview["stats"]["new"], 1)
        self.assertEqual(json.loads(self.invoke("imports")), [])
        saved = self.invoke("import-file", "foursquare", path, "--confirm", preview["confirm"])
        self.assertEqual(json.loads(saved)["state"], "saved")
        self.assertNotIn("omit", saved)
        self.assertEqual(len(json.loads(self.invoke("imports"))), 1)

    def test_sync_stdout_has_only_the_final_report(self):
        progress = StringIO()
        pages = [([checkin(2, "omit")], 3), ([checkin(1, "omit")], 3), ([], 3)]
        with patch("crumbs.foursquare.access_token", return_value="omit"), \
                patch("crumbs.foursquare.page", side_effect=pages), redirect_stderr(progress):
            report = self.invoke("sync-foursquare")
        self.assertEqual(json.loads(report), {"pages": 2, "read": 2, "new": 2, "changed": 0,
                                              "reported_total": 3, "reported_but_unavailable": 1})
        self.assertEqual(progress.getvalue().splitlines(), ["Read 1 of 3 check-ins", "Read 2 of 3 check-ins"])
        self.assertNotIn("omit", report)

    def test_interrupted_sync_leaves_stdout_empty(self):
        result, err = StringIO(), StringIO()
        pages = [([checkin(1, "omit")], None), ValueError("Page missing")]
        with patch("crumbs.foursquare.access_token", return_value="omit"), \
                patch("crumbs.foursquare.page", side_effect=pages), redirect_stdout(result), \
                redirect_stderr(err), self.assertRaises(SystemExit):
            cli.main(["sync-foursquare"])
        self.assertEqual(result.getvalue(), "")
        self.assertIn("Read 1 of unknown", err.getvalue())
        self.assertIn("Page missing", err.getvalue())
        self.assertNotIn("omit", err.getvalue())

    def test_inventory_and_local_readers(self):
        self.assertTrue(all(s["records"] == 0 for s in json.loads(self.invoke("sources"))))
        cases = {"tripit": ("import-tripit", "omit.ics"), "flighty": ("import-flighty", "omit.csv"),
                 "foursquare": ("import-foursquare", "omit.json"), "wanderings": ("import-locations", "omit.geojson")}
        (self.root / "omit.ics").write_text(calendar(event("omit", "Check-in: Fictional Inn")))
        write_csv(self.root / "omit.csv", flight())
        (self.root / "omit.json").write_text(json.dumps([checkin(1, "omit-venue")]))
        point = {"type": "Feature", "properties": {"ts": 1735689600000},
                 "geometry": {"type": "Point", "coordinates": [135, 35]}}
        (self.root / "omit.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [point]}))
        for command, filename in cases.values():
            for _ in range(2):
                stats = self.invoke(command, self.root / filename)
                self.assertIsInstance(json.loads(stats), dict)
                self.assertNotIn("omit", stats)
        report = self.invoke("sources")
        self.assertNotIn("omit", report)
        rows = {s["key"]: s for s in json.loads(report)}
        ledger = self.invoke("imports")
        self.assertNotIn("omit", ledger)
        batches = {b["source"]: b for b in json.loads(ledger)}
        self.assertEqual(len(json.loads(ledger)), len(cases))
        self.assertEqual(set(batches), set(cases))
        for b in batches.values():
            self.assertEqual((sum(b["retained"].values()), b["events"], b["undated"]), (1, 1, 0))
            self.assertEqual(b["first_day"], b["last_day"])
            self.assertTrue(b["started_utc"])
        self.assertEqual(json.loads(self.invoke("imports", "tripit")), [batches["tripit"]])
        self.assertEqual(set(rows), {s.key for s in sources.SOURCES})
        for key, (cmd, _) in cases.items():
            self.assertEqual(rows[key]["records"], 1)
            self.assertTrue(rows[key]["latest_import"])
            self.assertIn({"name": cmd, "online": False}, rows[key]["commands"])
        self.assertEqual({c["name"] for r in rows.values() for c in r["commands"] if c["online"]},
                         {"sync-foursquare", "places-fetch"})
        self.assertIn("cached", self.invoke("places-fetch", "--dry-run"))
        with patch("crumbs.foursquare.sync", return_value={"pages": 1}) as fake:
            self.invoke("sync-foursquare", "--full")
            self.assertTrue(fake.call_args.kwargs["full"])
        c = db.connect(self.db)
        self.addCleanup(c.close)
        self.assertEqual(c.execute("SELECT status FROM runs WHERE stage='sync-foursquare'").fetchone()[0], "ok")

    @skipUnless(shutil.which(images.MAGICK) and shutil.which("exiftool"), "needs image tools")
    def test_photo_scan(self):
        subprocess.run([images.MAGICK, "-size", "15x15", "xc:green", str(self.root / "synthetic.jpg")], check=True)
        stats = self.invoke("import-photos", self.root, "--scope", "omit-scope")
        self.assertIsInstance(json.loads(stats), dict)
        self.assertNotIn("omit", stats)
        report = self.invoke("sources")
        self.assertNotIn("omit", report)
        self.assertEqual(next(s["records"] for s in json.loads(report) if s["key"] == "photos"), 1)
        batch, = json.loads(self.invoke("imports", "photos"))
        self.assertEqual(batch["retained"], {"photos": 1})
        self.assertEqual((batch["events"], batch["undated"]), (1, 1))
        self.assertIsNone(batch["first_day"])

    @skipUnless(find_spec("osmium"), "install .[places]")
    def test_places_and_error_redaction(self):
        path = self.root / "omit.osm"
        path.write_text("""<osm version="0.6"><node id="1" lat="35" lon="135">
            <tag k="name" v="Fictional"/><tag k="tourism" v="hotel"/></node></osm>""")
        stats = self.invoke("import-places", path)
        self.assertIsInstance(json.loads(stats), dict)
        self.assertNotIn("omit", stats)
        batch, = json.loads(self.invoke("imports", "places"))
        self.assertEqual((batch["retained"], batch["events"]), ({"place_credits": 1}, 0))
        self.assertEqual(next(s["records"] for s in json.loads(self.invoke("sources")) if s["key"] == "places"), 1)
        for cmd in ("import-places", "import-foursquare", "import-locations", "import-tripit", "import-flighty"):
            err = StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit):
                cli.main([cmd, str(self.root / "omit-missing")])
            self.assertNotIn("omit", err.getvalue())
