"""Generate and open the same isolated travel archive a developer can use."""
from contextlib import closing
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest import TestCase, skipUnless

from crumbs import ask, checkins, config, db, events, history, images, lodging, pipeline, sources


@skipUnless(shutil.which("exiftool") and shutil.which(images.MAGICK) and find_spec("osmium") and find_spec("duckdb"),
            "needs ExifTool, ImageMagick and the places extra")
class FixtureTests(TestCase):
    def test_end_to_end_offline_import_and_isolation(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target, forbidden = tmp / "sample", tmp / "owner"
        env = {**os.environ, "CRUMBS_DATA_DIR": str(forbidden), "CRUMBS_DB": str(forbidden / "archive.db"),
               "CRUMBS_MODEL_PROFILE": "invalid"}
        cmd = [sys.executable, str(config.REPO_ROOT / "scripts/make_fixture.py"), str(target)]
        subprocess.run(cmd, check=True, capture_output=True, env=env, cwd=tmp)
        self.assertFalse(forbidden.exists())
        store = target / "store/crumbs.db"
        with closing(db.connect(store)) as c:
            db.init_schema(c)
            counts = {src["key"]: src["records"] for src in sources.inventory(c)}
            video_count = int(bool(shutil.which("ffmpeg") and shutil.which("ffprobe")))
            self.assertEqual(counts, {"photos": 4, "videos": video_count, "sam": 3, "wanderings": 32, "device": 0, "places": 3,
                                      "foursquare": 3, "tripit": 2, "flighty": 1, "calendar": 1, "msgvault": 0,
                                      "google-timeline": 2})
            for day in ("2025-03-01", "2025-03-02"):
                estimate, = events.on_day(c, day)["timeline"]
                self.assertEqual(estimate["starts_at"][:10], day)
                self.assertNotIn("place_key", estimate)
            self.assertEqual(pipeline.run(c, inference=False), {})
            self.assertEqual(pipeline.status(c)["pending"]["classify"], 4)
            check = checkins.timeline(c, {"directory": ["linked"]})
            self.assertEqual(check["total"], 1)
            self.assertEqual(check["items"][0]["name"], "Violet Harbor Cafe")
            answer = ask.ask(c, "When did I check in at Harbor Tea Room?")
            self.assertEqual(answer["status"], "answered")
            self.assertIn("Violet Harbor Cafe", answer["answer"])
            index = history.read(c, {})
            self.assertIn("Kite workshop", [p.get("name") for p in index["plans"] if p["provider"] == "calendar"])
            self.assertEqual((len(index["days"]), len(index["trips"])), (2, 1))
            stay, = lodging.evidence(c)["nights"]
            self.assertEqual(stay["plans"][0]["name"], "North Wind Inn")
            self.assertEqual(stay["checkins"][0]["name"], "North Wind Inn")
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
        before = store.read_bytes()
        result = subprocess.run(cmd, capture_output=True, env=env, cwd=tmp)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"new directory", result.stderr)
        self.assertEqual(store.read_bytes(), before)
        self.assertFalse(forbidden.exists())
