"""Offline region scans with generated binary patterns and disposable stores."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from crumbs import config, db, regions


KEY = "a" * 64


class RegionTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.c = db.connect(self.root / "store.db")
        self.addCleanup(self.c.close)
        db.init_schema(self.c)
        with self.c:
            self.c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES ('photos','sample','test')")
            self.c.execute("INSERT INTO media_items(content_hash,source_path,rel_path,import_id) "
                           "VALUES (?,'test','generated.jpg',1)", (KEY,))
        self.enterContext(patch.object(config, "ANALYSIS_DIR", self.root))
        (self.root / "masks").mkdir()
        self.mask = self.root / "masks" / f"{KEY}__sign.png"
        self.record = {"file": f"{KEY}.jpg", "prompts": {"sign": {"n": 3, "top": .94, "coverage": .25}, "menu": {"n": 0}}}
        self.manifest(self.record)
        Image.new("RGB", (100, 80)).save(self.root / f"{KEY}.jpg")
        self.pattern()

    def pattern(self, factor=1):
        shape = Image.new("L", (10 * factor, 8 * factor))
        shape.paste(255, tuple(n * factor for n in (1, 2, 6, 6)))
        shape.save(self.mask)

    def manifest(self, *items):
        (self.root / "results.jsonl").write_text("".join(json.dumps(item) + "\n" for item in items))

    def test_valid_boxes_and_replay(self):
        self.manifest(self.record, {"file": KEY + "-1.jpg"}, {**self.record, "file": "b" * 64 + ".jpg"})
        stats = regions.import_sam(self.c, self.root)
        self.assertEqual(stats, {"photos": 1, "new": 1, "usable": 1, "unknown_photo": 1, "auxiliary": 1})
        self.assertEqual(regions.import_sam(self.c, self.root)["new"], 0)
        sql = "SELECT x0,y0,x1,y1,score,prompt,coverage,provenance FROM current_regions"
        self.assertEqual([tuple(r) for r in self.c.execute(sql)], [(1, 2, 6, 6, .94, "sign", .25, "inferred")])
        scan, = self.c.execute("SELECT prompts_json FROM region_scans")
        self.assertEqual(json.loads(scan[0])["menu"], {"n": 0})
        self.pattern(2)
        self.assertEqual(regions.import_sam(self.c, self.root)["new"], 1)
        self.assertEqual(self.c.execute("SELECT count(*) FROM regions").fetchone()[0], 2)
        self.assertEqual([tuple(r)[:4] for r in self.c.execute(sql)], [(2, 4, 12, 12)])

    def test_bad_masks_remain_diagnostics_only(self):
        self.mask.write_bytes(b"broken")
        self.assertEqual(regions.import_sam(self.c, self.root)["unreadable"], 1)
        Image.new("L", (10, 8), 255).save(self.mask)
        self.assertEqual(regions.import_sam(self.c, self.root)["coverage"], 1)
        Image.new("L", (8, 10), 255).save(self.mask)
        self.assertEqual(regions.import_sam(self.c, self.root)["aspect"], 1)
        Image.new("L", (10, 8), 128).save(self.mask)
        self.assertEqual(regions.import_sam(self.c, self.root)["invalid"], 1)
        Image.new("L", (10, 8), 0).save(self.mask)
        self.manifest({"file": f"{KEY}.jpg", "prompts": {"sign": {"n": 1, "top": .8, "coverage": 0}}})
        self.assertEqual(regions.import_sam(self.c, self.root)["empty"], 1)
        self.assertFalse(self.c.execute("SELECT 1 FROM current_regions").fetchall())

    def test_malformed_input_never_partially_imports_or_reports_paths(self):
        for bad in (self.record, {"file": "../private.jpg"},
                    {"file": "b" * 64 + ".jpg", "prompts": {"../private": {}}}):
            self.manifest(self.record, bad)
            with self.assertRaisesRegex(ValueError, "^Invalid SAM result at line 2$"):
                regions.import_sam(self.c, self.root)
        self.assertFalse(self.c.execute("SELECT 1 FROM region_scans").fetchall())
