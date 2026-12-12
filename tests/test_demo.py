"""Manifest coverage and provenance checks over synthetic records."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from crumbs import config, db
from demo.manifest import build_demo_manifest, save_manifest


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.conn = db.connect(self.root / "crumbs.db")
        db.init_schema(self.conn)
        self.conn.execute("INSERT INTO source_imports (kind,scope,source_ref) VALUES ('photos','synthetic','synthetic')")
        for mid in (1, 2):
            self.conn.execute("INSERT INTO media_items (id,content_hash,source_path,rel_path,import_id) "
                              "VALUES (?,?,'synthetic','synthetic.jpg',1)", (mid, str(mid)))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def build(self):
        return build_demo_manifest(self.conn)

    def test_rehearsal_command_reads_only_and_isolates_the_manifest(self):
        store = self.root / "store"
        env = {**os.environ, "CRUMBS_DATA_DIR": str(store), "CRUMBS_DB": str(self.root / "crumbs.db")}
        result = subprocess.run([sys.executable, "-m", "demo.manifest"], env=env,
                                capture_output=True, text=True, check=True)
        manifest = store / "demo" / "manifest.json"
        self.assertEqual(json.loads(manifest.read_text()), self.build())
        self.assertEqual(manifest.stat().st_mode & 0o777, 0o600)
        self.assertEqual(manifest.parent.stat().st_mode & 0o777, 0o700)
        self.assertFalse((self.root / "demo").exists())
        self.assertNotIn("beats", result.stdout)
        profile = dict(env, CRUMBS_MODEL_PROFILE="invalid")
        failed = subprocess.run([sys.executable, "-m", "demo.manifest"], env=profile, capture_output=True)
        self.assertIn(b"model profile", failed.stderr)
        env["CRUMBS_DB"] = str(self.root / "missing.db")
        missing = subprocess.run([sys.executable, "-m", "demo.manifest"], env=env, capture_output=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertFalse(Path(env["CRUMBS_DB"]).exists())

    def test_no_redirect_to_shared_destinations_or_existing_symlink(self):
        store = self.root / "store"
        store.mkdir()
        dest = store / "demo"
        dest.symlink_to(self.root)
        with patch.object(config, "DATA_DIR", store):
            with self.assertRaises(ValueError):
                save_manifest({})
            dest.unlink()
            dest.mkdir()
            dest.chmod(0o755)
            with self.assertRaises(ValueError):
                save_manifest({})
            dest.chmod(0o700)
            trap = self.root / "target"
            trap.write_text("original")
            (dest / "manifest.json").symlink_to(trap)
            save_manifest({})
            self.assertEqual(trap.read_text(), "original")
            self.assertEqual((dest / "manifest.json").read_text(), "{}")

    def test_one_latest_production_category_per_photo_and_only_user_labels(self):
        # Older production read, newer production read, then a newer comparator
        # read: only the latest *production* category counts (AUDIT BUG-03).
        for model, category in (("muse-glimmer-30b", "trip"), ("muse-glimmer-30b", "food"), ("pe-core-l14-336", "personal")):
            self.conn.execute("INSERT INTO classifications (media_id,model,checkpoint,labels_json) "
                              "VALUES (1,?,'synthetic',?)", (model, json.dumps({"category": category})))
        self.conn.execute("INSERT INTO labels (media_id,field,value,source) VALUES (1,'category','food','model')")
        self.conn.execute("INSERT INTO labels (media_id,field,value,source) VALUES (2,'category','other','user')")
        self.conn.commit()
        out = self.build()
        self.assertEqual(out["beats"]["categories"], {"food": 1, "unclassified": 1})
        self.assertEqual(out["beats"]["unlabeled_for_scoring"], 1)
        self.assertTrue(any("1 photo still has" in gap for gap in out["verdict"]["gaps"]))
        self.assertFalse(out["verdict"]["public_video_ready"])

    def test_strong_resolution_requires_text_for_signage_beat(self):
        self.conn.execute("INSERT INTO places (id,external_id,name,lat,lon,source) "
                          "VALUES (1,'synthetic:1','Synthetic Cafe',0,0,'synthetic')")
        for vid, evidence in ((1, "gps"), (2, "signage-text")):
            self.conn.execute("INSERT INTO visits (id,created_by) VALUES (?,'synthetic')", (vid,))
            self.conn.execute("INSERT INTO visit_place_candidates "
                              "(visit_id,place_id,distance_m,evidence,score,created_by) "
                              "VALUES (?,1,0,?,1,'synthetic')", (vid, evidence))
            self.conn.execute("INSERT INTO visit_resolutions "
                              "(visit_id,top_place_id,status,tier,reasons_json,created_by) "
                              "VALUES (?,1,'candidate-strong','strong','[]','synthetic')", (vid,))
        self.conn.commit()
        out = self.build()
        self.assertEqual([r["visit_id"] for r in out["beats"]["signage_strong"]], [2])
        self.assertFalse(out["verdict"]["can_demo_pipeline_end_to_end"])


if __name__ == "__main__":
    unittest.main()
