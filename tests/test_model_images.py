"""Exercise hosted image paths without making a network request."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock, patch

from crumbs import agent, classify, config, decision, extract, images, model_endpoints
from test_checkins import fixture
from test_model_pipeline import EVIDENCE, TRIAGE


@skipUnless(shutil.which(images.MAGICK) and shutil.which("exiftool"), "needs ImageMagick and exiftool")
class ModelImageTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "hash1.jpg"
        subprocess.run([images.MAGICK, "-size", "64x32", "xc:teal", str(self.path)], check=True)
        subprocess.run(["exiftool", "-q", "-overwrite_original", "-EXIF:GPSLatitude=1",
                        "-EXIF:GPSLongitude=2", "-EXIF:ImageDescription=synthetic-test-description",
                        "-XMP:Label=synthetic-test-label", "-Comment=synthetic-test-comment", str(self.path)],
                       check=True)
        self.original = self.path.read_bytes()
        self.assertIn(b"Exif\x00\x00", self.original)
        self.assertIn(b"synthetic-test", self.original)

    def assert_stripped(self, url):
        raw = base64.b64decode(url.removeprefix("data:image/jpeg;base64,"), validate=True)
        self.assertNotIn(b"synthetic-test", raw)
        self.assertNotIn(b"Exif\x00\x00", raw)
        info = subprocess.check_output(["exiftool", "-json", "-GPS:all", "-EXIF:all", "-XMP:all",
                                        "-ImageWidth", "-ImageHeight", "-"], input=raw)
        item = json.loads(info)[0]
        item.pop("SourceFile")
        self.assertEqual(item, {"ImageWidth": 64, "ImageHeight": 32})

    def test_import_and_all_remote_image_routes_strip_existing_copies(self):
        from crumbs.importer import make_analysis_image

        generated = self.root / "new.jpg"
        self.assertTrue(make_analysis_image(self.path, generated))
        self.assertNotIn(b"synthetic-test", generated.read_bytes())
        hosted = model_endpoints.Endpoint("https://example.test/v1", "model", "openai", local=False)
        sdk = MagicMock()
        sdk.classify.return_value = {"category": "unknown", "evidence_types": []}
        decision.classify_photo(sdk, self.path, hosted)
        self.assert_stripped(sdk.classify.call_args.kwargs["image"])
        conn = fixture()
        self.addCleanup(conn.close)
        replies = [{"choices": [{"message": {"content": json.dumps(data)}}]} for data in (TRIAGE, EVIDENCE, "test")]
        with patch.object(config, "ANALYSIS_DIR", self.root), patch.object(model_endpoints, "endpoint", return_value=hosted), \
                patch.object(model_endpoints, "chat", side_effect=replies) as chat:
            classify.classify_one(self.path)
            extract.extract_one(self.path)
            agent._vision(conn, 1, "Read the sign")
        self.assertEqual(chat.call_count, 3)
        for call in chat.call_args_list:
            image = call.args[1]["messages"][-1]["content"][0]["image_url"]["url"]
            self.assert_stripped(image)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_lan_and_bad_images(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(config, "GLIMMER_URL", "http://example.test:8080"):
            target = model_endpoints.endpoint("vision")
            self.assertFalse(target.local)
            self.path.write_bytes(b"invalid jpeg")
            with patch.object(model_endpoints, "chat") as chat, self.assertRaisesRegex(ValueError, "strip metadata"):
                extract.extract_one(self.path)
            chat.assert_not_called()
