"""Generated WebP and Digital Negative inputs. No camera files are stored."""

from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image, TiffImagePlugin as tiff, features

from crumbs import config, crops, db, images, importer, originals


def dng(path):
    """Minimal uncompressed color filter array, DNG 1.4 tags in a TIFF container."""
    flags = tiff.ImageFileDirectory_v2()
    diagonal = [1000, 0, 0, 0, 1000, 0, 0, 0, 1000]
    for key, typ, value in [
        (254, 4, 0), (262, 3, 32803), (271, 2, "Test"), (272, 2, "Synthetic"),
        (33421, 3, (2, 2)), (33422, 1, bytes([0, 1, 1, 2])),
        (50706, 1, bytes([1, 4, 0, 0])), (50707, 1, bytes([1, 1, 0, 0])),
        (50708, 2, "Test Synthetic"), (50714, 5, 0), (50717, 4, 65535),
        (50721, 10, tuple(tiff.IFDRational(v, 1000) for v in diagonal)),
        (50728, 5, (1, 1, 1)), (50778, 3, 21),
    ]:
        flags.tagtype[key] = typ
        flags[key] = value
    Image.new("I;16", (240, 160), 23080).save(path, format="TIFF", tiffinfo=flags)


def webp(path, *, animated):
    image = Image.new("RGBA", (240, 160), (0, 0, 0, 0))
    image.paste("red", (0, 0, 120, 160))
    # Force the encoded rectangle to include the transparent band.
    image.paste("green", (224, 144, 240, 160))
    frames = [Image.new("RGB", (240, 160), "blue")] if animated else []
    image.save(path, save_all=animated, append_images=frames, duration=50, lossless=True)


def tags(files):
    subprocess.run(["exiftool", "-overwrite_original", "-DateTimeOriginal=2025:01:06 22:37:46",
                    "-OffsetTimeOriginal=+05:45", "-Orientation#=6", "-GPSLatitude=12", "-GPSLongitude=24",
                    "-GPSLatitudeRef=N", "-GPSLongitudeRef=E", *files], capture_output=True, check=True)


@skipUnless(shutil.which(images.MAGICK) and shutil.which("exiftool"), "needs image tools")
class PhotoFormatTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.photos = self.root / "input"
        self.photos.mkdir()
        self.c = db.connect(self.root / "test.db")
        self.addCleanup(self.c.close)
        db.init_schema(self.c)
        self.enterContext(patch.object(config, "ANALYSIS_DIR", self.root / "analysis"))
        self.enterContext(patch.object(config, "DATA_DIR", self.root / "store"))

    def check(self, path):
        c = self.c
        tags([path])
        if path.suffix.lower() == ".webp":
            with Image.open(path) as encoded:
                self.assertEqual(encoded.getpixel((200, 80))[3], 0)
        original = path.read_bytes()
        result = importer.import_photos(c, self.photos, "generated")
        self.assertEqual((result["inserted"], result["analysis_failed"]), (1, 0))
        row = c.execute("SELECT * FROM media_items").fetchone()
        self.assertEqual((row["gps_lat"], row["gps_lon"], row["width"], row["height"]), (12, 24, 240, 160))
        self.assertEqual((row["captured_local"], row["captured_offset_min"]), ("2025-01-06 22:37:46", 345))
        analysis = config.ANALYSIS_DIR / (row["content_hash"] + ".jpg")
        self.assertEqual(images.jpeg_status(analysis, 1024), "ok")
        preview = images.ensure_preview(row["content_hash"])
        self.assertEqual(images.jpeg_status(preview, 640), "ok")
        with Image.open(analysis) as im:
            self.assertEqual(im.size, (160, 240))
            if path.suffix.lower() == ".webp":
                self.assertGreater(im.getpixel((80, 30))[0], 245)
                self.assertLess(im.getpixel((80, 30))[2], 10)
                self.assertTrue(all(ch > 245 for ch in im.getpixel((80, 200))))
        self.assertEqual(path.read_bytes(), original)
        with c:
            c.execute("INSERT INTO runs(stage,created_by) VALUES ('import-sam','test')")
            c.execute("""INSERT INTO region_scans(media_id,import_id,run_id,model,prompts_json)
                         VALUES(1,1,1,'synthetic','{}')""")
            c.execute("""INSERT INTO regions(scan_id,prompt,score,coverage,width,height,x0,y0,x1,y1,mask_hash)
                         VALUES(1,'sign',0.9,0.2,160,240,20,20,110,80,'test')""")
        payload, source = crops.crop(c, 1, 1)
        self.assertEqual(source, "original")
        with Image.open(BytesIO(payload)) as cropped:
            self.assertEqual(len(cropped.getexif()), 0)
            self.assertEqual(cropped.size, (106, 70))
            if path.suffix.lower() == ".webp":
                self.assertGreater(cropped.getpixel((40, 25))[0], 245)
                self.assertLess(cropped.getpixel((40, 25))[2], 10)
        self.assertEqual(importer.import_photos(c, self.photos, "generated")["duplicate"], 1)
        path.rename(path.with_name("moved" + path.suffix))
        self.assertEqual(originals.relink(c, self.photos)["linked"], 1)

    @skipUnless(features.check("webp"), "Pillow needs WebP support")
    def test_still(self):
        path = self.photos / "color.WeBp"
        webp(path, animated=False)
        self.check(path)

    @skipUnless(features.check("webp"), "Pillow needs WebP support")
    def test_first_animation_frame_with_orientation(self):
        path = self.photos / "animation.webp"
        webp(path, animated=True)
        self.check(path)

    def test_raw(self):
        formats = subprocess.check_output([images.MAGICK, "-list", "format"], text=True)
        if " DNG " not in formats:
            self.skipTest("ImageMagick needs a DNG decoder")
        path = self.photos / "generated.DNG"
        dng(path)
        self.check(path)
        self.assertEqual(self.c.execute("SELECT camera_model FROM media_items").fetchone()[0], "Synthetic")

    def test_invalid_webp_keeps_hash_and_does_not_publish_pixels(self):
        (self.photos / "invalid.webp").write_bytes(b"RIFF")
        self.assertEqual(importer.import_photos(self.c, self.photos, "test")["analysis_failed"], 1)
        self.assertEqual(list(config.ANALYSIS_DIR.iterdir()), [])
        self.assertEqual(self.c.execute("SELECT count(*) FROM media_items").fetchone()[0], 1)
