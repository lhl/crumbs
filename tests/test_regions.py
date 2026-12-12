"""Offline region scans with generated binary patterns and disposable stores."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from crumbs import config, db, region_eval, regions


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
        shape.paste(255, (factor, 2 * factor, 6 * factor, 6 * factor))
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

    def test_routing_uses_one_current_box_and_separates_cache_and_comparators(self):
        c = self.c
        self.assertEqual(region_eval.evaluate(c)["scanned"], 0)
        regions.import_sam(c, self.root)
        self.assertEqual(region_eval.evaluate(c)["without_classification"], 1)
        self.record["prompts"]["sign"]["top"] = .7
        self.pattern(2)
        self.manifest(self.record)
        regions.import_sam(c, self.root)
        with c:
            c.execute("""INSERT INTO classifications(media_id,model,checkpoint,labels_json)
                         VALUES (1,'muse-glimmer-30b','synthetic','{"category":"other","evidence_types":[]}')""")
            c.execute("""INSERT INTO extractions(media_id,model,checkpoint,role,data_json)
                         VALUES (1,'muse-glimmer-30b','synthetic','comparator','{}')""")
            c.execute("""INSERT INTO labels(media_id,field,value,method)
                         VALUES (1,'category','other','sample'),(1,'evidence','sign','sample')""")
        path = self.root / "test.jsonl"
        path.write_text(json.dumps({"file": KEY + ".jpg", "category": "trip", "evidence_types": ["sign"]}))
        changes = c.total_changes
        report = region_eval.evaluate(c, [f"sign={path}"])
        self.assertEqual(c.total_changes, changes)
        self.assertEqual((report["scanned"], report["without_classification"]), (1, 0))
        self.assertEqual(report["prompts"]["menu"]["no_detection"], 1)
        self.assertEqual(report["prompts"]["sign"]["usable"], 1)
        self.assertEqual(report["routes"]["any"]["photos"], 0)
        self.assertNotIn(KEY, json.dumps(report))
        self.assertEqual(report["common_sign"], report["sample_sign"])
        section = report["sample_sign"]
        self.assertEqual((section["missed_marks"], section["unread_missed_marks"]), (1, 1))
        run, = section["with_sign_prediction"]
        self.assertEqual(run["thresholds"], section["boxes_only"])
        self.assertEqual(run["thresholds"][1], {"min_score": .7, "added": 1, "marked": 1,
                                                "unread": 1, "unread_marked": 1})
        self.assertEqual(run["thresholds"][2]["added"], 0)
        with c:
            c.execute("UPDATE extractions SET role='production'")
        section = region_eval.evaluate(c)["routes"]["sign"]
        self.assertEqual((section["missed_marks"], section["unread_missed_marks"]), (1, 0))
        self.assertEqual(section["thresholds"][0]["unread"], 0)
        with c:
            c.execute("""UPDATE classifications SET labels_json='{"category":"food"}'""")
        section = region_eval.evaluate(c)["routes"]["sign"]
        self.assertEqual((section["active"], section["thresholds"][0]["added"]), (1, 0))

    def test_removing_one_batch_reveals_earlier_region_and_preserves_masks(self):
        from crumbs.sources import removal

        regions.import_sam(self.c, self.root)
        self.pattern(2)
        regions.import_sam(self.c, self.root)
        plan = removal.remove(self.c, 3)
        self.assertEqual(plan["effects"]["current_replacements"], 1)
        self.assertEqual(plan["batch"]["retained"], {"scans": 1, "boxes": 1})
        removal.remove(self.c, 3, plan["confirmation"])
        self.assertEqual([r[0] for r in self.c.execute("SELECT width FROM current_regions")], [10])
        self.assertTrue(self.mask.is_file())

    def test_bad_masks_remain_diagnostics_only(self):
        self.mask.write_bytes(b"broken")
        self.assertEqual(regions.import_sam(self.c, self.root)["unreadable"], 1)
        self.assertEqual(region_eval.evaluate(self.c)["prompts"]["sign"],
                         {"scanned": 1, "no_detection": 0, "unusable": 1, "usable": 0})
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

    def test_owner_only_region_crops_are_scoped_and_stripped(self):
        from io import BytesIO
        import os
        import httpx
        from asgi_server import live_api
        from crumbs import api

        regions.import_sam(self.c, self.root)
        env = {"CRUMBS_API_TOKEN": "generated-owner", "CRUMBS_AGENT_TOKEN": "generated-agent"}
        with patch.dict(os.environ, env):
            app = api.create_app(db.ThreadLocalConnection(self.root / "store.db"))
        with live_api(app) as url, httpx.Client(base_url=url, trust_env=False) as client:
            path = "/v1/media/1/regions"
            client.headers["Authorization"] = "Bearer generated-agent"
            for resource in (path, path + "/1"):
                self.assertEqual(client.get(resource).status_code, 403)
            client.headers["Authorization"] = "Bearer generated-owner"
            region, = client.get(path).json()["regions"]
            self.assertEqual((region["x"], region["y"], region["width"], region["height"]), (.1, .25, .5, .5))
            self.assertNotIn(KEY, str(region))
            preview = client.get(path + "/1")
            self.assertEqual(preview.headers["x-crumbs-crop-source"], "analysis")
            self.assertEqual(preview.headers["cache-control"], "no-store")
            self.assertEqual(preview.headers["content-type"], "image/jpeg")
            with Image.open(BytesIO(preview.content)) as im:
                self.assertEqual(im.size, (58, 48))
            self.assertEqual(client.get("/v1/media/2/regions/1").status_code, 404)
            self.assertEqual(client.get(path + "/999").status_code, 404)

    def test_oriented_original_is_verified_and_never_sent_verbatim(self):
        from io import BytesIO
        from hashlib import sha256
        from crumbs import crops

        regions.import_sam(self.c, self.root)
        original = self.root / "original.jpg"
        exif = Image.Exif()
        exif[274], exif[270] = 6, "synthetic metadata"
        img = Image.new("RGB", (800, 1000), "white")
        img.paste((255, 0, 0), (200, 400, 600, 900))
        img.save(original, exif=exif, quality=94)
        key = sha256(original.read_bytes()).hexdigest()
        preview = self.root / f"{key}.jpg"
        (self.root / f"{KEY}.jpg").rename(preview)
        with self.c:
            self.c.execute("UPDATE media_items SET content_hash=?,source_path=?", (key, str(original)))
        result = crops.crop(self.c, 1, 1)
        assert result is not None
        data, source = result
        self.assertEqual(source, "original")
        with Image.open(BytesIO(data)) as im:
            self.assertEqual(im.size, (580, 464))
            self.assertFalse(im.getexif())
            center, edge = im.getpixel((290, 220)), im.getpixel((1, 1))
            assert isinstance(center, tuple) and isinstance(edge, tuple)
            self.assertLess(center[1], 10)
            self.assertGreater(edge[1], 240)
        from crumbs.originals import relink

        new_dir = self.root / "renamed"
        new_dir.mkdir()
        moved = original.rename(new_dir / "moved.jpeg")
        original.write_bytes(preview.read_bytes())
        def source_used():
            result = crops.crop(self.c, 1, 1)
            assert result is not None
            return result[1]

        self.assertEqual(source_used(), "analysis")
        self.assertEqual(relink(self.c, new_dir)["linked"], 1)
        self.assertEqual(source_used(), "original")
        from crumbs.sources import removal
        removal.remove(self.c, 3, removal.remove(self.c, 3)["confirmation"])
        self.assertEqual(source_used(), "analysis")
        self.assertEqual(relink(self.c, new_dir)["linked"], 1)
        moved.write_bytes(b"replaced")
        preview.unlink()
        self.assertIsNone(crops.crop(self.c, 1, 1))

    def test_compare_excludes_unlabeled_and_never_writes_results(self):
        from crumbs import crop_eval, labels
        from test_model_check import extraction

        regions.import_sam(self.c, self.root)
        with patch("crumbs.extract.extract_one") as model:
            self.assertEqual(crop_eval.compare(self.c)["complete"], 0)
            model.assert_not_called()
        labels.save(self.c, 1, {"category": "trip", "visible_name": "North Wind Inn", "revision": 0})
        before = self.c.total_changes
        with patch("crumbs.extract.extract_one", side_effect=[extraction("blank"), extraction("menu"),
                                                             extraction("sign")]):
            report = crop_eval.compare(self.c)
        self.assertEqual(report["complete"], 1)
        self.assertEqual(report["scores"]["region"]["name_hits"], 1)
        self.assertEqual(report["scores"]["whole"]["name_hits"], 0)
        self.assertEqual(report["by_crop_source"]["analysis"], report["scores"])
        self.assertNotIn("North Wind", str(report))
        self.assertEqual(self.c.total_changes, before)
        with patch("crumbs.extract.extract_one", side_effect=[extraction("sign"), ValueError("bad reply")]):
            failed = crop_eval.compare(self.c)
        self.assertEqual((failed["complete"], failed["failed"], failed["reads"]), (0, 1, 2))
        self.assertEqual(failed["scores"]["whole"]["labeled"], 0)
        self.assertNotIn("bad reply", str(failed))
