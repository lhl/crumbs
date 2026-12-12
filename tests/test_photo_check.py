"""Verify decoded copies and hash matches without leaking private file data."""

from contextlib import closing, redirect_stdout
from io import StringIO
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image

from crumbs import cli, config, db, images, importer, photo_check


class PhotoCheckTests(TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(TemporaryDirectory()))
        self.analysis = root / "analysis"
        self.analysis.mkdir()
        self.enterContext(patch.multiple(config, DATA_DIR=root, DB_PATH=root / "store.db",
                                         ANALYSIS_DIR=self.analysis, REPO_ROOT=root))
        self.original = root / "omit-source.jpg"
        self.image = Image.new("RGB", (12, 10), "teal")
        self.image.save(self.original)
        self.digest = importer.content_hash(self.original)
        self.path = self.analysis / (self.digest + ".jpg")
        self.path.write_bytes(self.original.read_bytes())
        self.c = self.enterContext(closing(db.connect(root / "store.db")))
        db.init_schema(self.c)
        with self.c:
            self.c.execute("INSERT INTO source_imports (kind,scope,source_ref) VALUES ('photos','omit','omit')")
            self.c.execute("INSERT INTO media_items(content_hash,source_path,rel_path,import_id) VALUES(?,?,?,1)",
                           (self.digest, self.original.name, self.original.name))

    def test_cli_and_marker_false_positive(self):
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["verify-photos"]), 0)
        self.assertEqual(json.loads(out.getvalue())["originals"], {"matched": 1})
        self.assertNotIn("omit", out.getvalue())
        self.assertNotIn(self.digest, out.getvalue())
        self.path.write_bytes(b"\xff\xd8not a decodable JPEG\xff\xd9")
        self.assertTrue(importer._complete_jpeg(self.path))
        self.original.write_bytes(b"replaced")
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["verify-photos"]), 1)
        report = json.loads(out.getvalue())
        self.assertEqual((report["analysis"], report["originals"]), ({"invalid": 1}, {"mismatch": 1}))
        self.assertEqual(report["issues"], 2)
        self.assertEqual(self.original.read_bytes(), b"replaced")

    def test_missing_caches_and_metadata_in_analysis_only(self):
        self.original.unlink()
        self.image.save(self.path, comment=b"omit comment")
        report = photo_check.verify(self.c)
        self.assertEqual(report["issues"], 0)
        self.assertEqual(report["analysis"], {"metadata": 1})
        self.assertEqual(report["originals"], {"missing": 1})
        self.path.unlink()
        self.assertEqual(photo_check.verify(self.c)["analysis"], {"missing": 1})
        self.image.resize((1025, 1)).save(self.path)
        self.assertEqual(photo_check.verify(self.c)["analysis"], {"oversized": 1})

    @skipUnless(shutil.which(importer.MAGICK), "needs ImageMagick")
    def test_preview_cache_replaces_metadata_and_refuses_symlinks(self):
        cached = self.root / "previews" / self.path.name
        cached.parent.mkdir()
        self.image.save(cached, comment=b"omit comment")
        self.assertEqual(photo_check.verify(self.c)["small"], {"metadata": 1})
        self.assertEqual(images.ensure_preview(self.digest), cached)
        self.assertNotIn(b"omit comment", cached.read_bytes())
        self.assertEqual(photo_check.verify(self.c)["small"], {"ok": 1})
        cached.unlink()
        cached.symlink_to(self.original)
        self.assertIsNone(images.ensure_preview(self.digest))
        self.assertEqual(photo_check.verify(self.c)["small"], {"symlink": 1})
        self.assertEqual(importer.content_hash(self.original), self.digest)
