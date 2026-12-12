"""End-to-end over a synthetic corpus (AUDIT BUG-37, BUG-36).

Generates a tiny photo tree with ImageMagick + exiftool (solid-color JPEGs,
synthetic EXIF times, offsets, and GPS at public city centers) and a
synthetic Wanderings-style track, then runs the real stages in order:

  import-photos -> import-locations -> tz -> group -> stays -> (model output)
  -> candidates -> correlate -> reconcile -> ask

Glimmer is not available in tests, so its classification and extraction
rows are inserted as fixed synthetic output, exactly where `classify` and
`extract` would write them. Skipped when exiftool or ImageMagick is missing.
Nothing here is real personal data, and nothing is written outside a
temporary directory.
"""

import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from crumbs.images import MAGICK
from crumbs import config, db, places, runs, tz
from crumbs.ask import ask
from crumbs.group import group_all
from crumbs.importer import import_photos
from crumbs.locations import correlate, derive_stays, import_wanderings
from crumbs.reconcile import reconcile_all

HOME = (35.6812, 139.7671)          # Tokyo Station area (public)
LUNCH = (35.0037, 135.7788)         # Gion area, Kyoto (public)
GARDEN = (35.0394, 135.7292)        # Kinkaku-ji (public)
TOOLS = shutil.which("exiftool") and shutil.which(MAGICK)


def _jpeg(path: Path, color: str, tags: list[str]):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([MAGICK, "-size", "32x32", f"xc:{color}", str(path)], check=True, capture_output=True)
    if tags:
        subprocess.run(["exiftool", "-q", "-overwrite_original", *tags, str(path)], check=True, capture_output=True)


def _exif(local: str, offset: str | None, pos):
    tags = [f"-DateTimeOriginal={local}"]
    if offset:
        tags.append(f"-OffsetTimeOriginal={offset}")
    if pos:
        lat, lon = pos
        tags += [f"-GPSLatitude={abs(lat)}", f"-GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
                 f"-GPSLongitude={abs(lon)}", f"-GPSLongitudeRef={'E' if lon >= 0 else 'W'}"]
    return tags


def _track(path: Path):
    """Nights at home Jan-Mar 2025 (Tokyo, UTC+9), and a Kyoto day on Mar 1."""
    feats = []

    def add(utc: datetime, pos, acc=10):
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [pos[1], pos[0]]},
                      "properties": {"ts": int(utc.timestamp() * 1000), "acc": acc}})
    day = datetime(2025, 1, 1, tzinfo=timezone.utc)
    while day < datetime(2025, 4, 1, tzinfo=timezone.utc):
        if day.date().isoformat() not in ("2025-02-28", "2025-03-01"):
            add(day + timedelta(hours=14), HOME)            # 23:00 local
            add(day + timedelta(hours=14, minutes=50), HOME)
        day += timedelta(days=1)
    for hhmm, pos in (("02:50", LUNCH), ("03:00", LUNCH), ("03:20", LUNCH), ("03:40", LUNCH),
                      ("06:00", GARDEN), ("06:40", GARDEN)):         # 11:50-15:40 local
        h, m = map(int, hhmm.split(":"))
        add(datetime(2025, 3, 1, h, m, tzinfo=timezone.utc), pos)
    path.write_text(json.dumps({"type": "FeatureCollection", "features": feats}))


@unittest.skipUnless(TOOLS, "needs exiftool and ImageMagick")
class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.photos = root / "photos"
        p = self.photos / "2025"
        _jpeg(p / "02/28/home.jpg", "gray", _exif("2025:02:28 19:00:00", "+09:00", HOME))
        _jpeg(p / "03/01/sign.jpg", "orange", _exif("2025:03:01 12:05:00", "+09:00", LUNCH))
        _jpeg(p / "03/01/eel1.jpg", "brown", _exif("2025:03:01 12:15:00", "+09:00", LUNCH))
        _jpeg(p / "03/01/eel2.jpg", "brown", _exif("2025:03:01 12:20:00", "+09:00", LUNCH))
        _jpeg(p / "03/01/garden.jpg", "green", _exif("2025:03:01 15:10:00", "+09:00", GARDEN))
        _jpeg(p / "03/01/PXL_20250301_153000123.jpg", "green", [])        # time from the file name only
        _jpeg(p / "03/02/IMG_0001.jpg", "blue", [])                        # date from the folder only
        _jpeg(p / "03/01/cam360.jpg", "white", _exif("2025:03:01 15:20:00", None, (0.0, 0.0)))  # no fix
        self.track = root / "track.geojson"
        _track(self.track)
        self.conn = sqlite3.connect(root / "crumbs.db")
        self.conn.row_factory = sqlite3.Row
        db.init_schema(self.conn)
        self.patch = unittest.mock.patch.object(config, "ANALYSIS_DIR", root / "analysis")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def _model_output(self):
        """What `classify` and `extract` would write (Glimmer is not available in tests)."""
        ids = {Path(r["rel_path"]).name: r["id"] for r in self.conn.execute("SELECT id, rel_path FROM media_items")}
        for name, mid in ids.items():
            cat = "food" if name in ("sign.jpg", "eel1.jpg", "eel2.jpg") else "sightseeing"
            self.conn.execute("INSERT INTO classifications (media_id, model, checkpoint, labels_json) VALUES (?, ?, 'synthetic', ?)",
                              (mid, config.PRODUCTION_MODEL, json.dumps({"category": cat})))
        extractions = {
            "sign.jpg": {"visible_text": "SYNTH EEL", "place_name_candidates": [{"name": "SYNTH EEL", "basis": "signage"}]},
            "eel1.jpg": {"dish_candidates": [{"name": "grilled eel rice bowl", "basis": "seen"}]},
        }
        for name, data in extractions.items():
            self.conn.execute("INSERT INTO extractions (media_id, model, checkpoint, data_json) VALUES (?, ?, 'synthetic', ?)",
                              (ids[name], config.PRODUCTION_MODEL, json.dumps(data)))
        # The place registry, as `places-fetch` would cache it for the lunch cell.
        self.conn.execute("INSERT INTO places (external_id, name, kind, lat, lon, source, names_json) VALUES "
                          "('osm:node/900001', 'Synth Eel', 'restaurant', ?, ?, 'osm-overpass', '[]'), "
                          "('osm:node/900002', 'Synthetic Tea House', 'cafe', ?, ?, 'osm-overpass', '[]')",
                          (LUNCH[0] + 0.0002, LUNCH[1], LUNCH[0] - 0.0008, LUNCH[1]))
        for cell in places.cells_around(*LUNCH, 300):
            self.conn.execute("INSERT INTO place_fetch_cells (cell, source, places_found) VALUES (?, 'osm-overpass', 2)",
                              (places.cell_key(cell),))
        self.conn.commit()
        return ids

    def test_pipeline(self):
        c = self.conn
        imported = import_photos(c, self.photos, "synthetic e2e")
        self.assertEqual((imported["scanned"], imported["inserted"], imported["analysis_failed"]), (8, 8, 0))
        times = {Path(r["rel_path"]).name: r for r in c.execute("SELECT * FROM media_items")}
        self.assertEqual(times["sign.jpg"]["captured_offset_min"], 540)
        self.assertEqual(times["PXL_20250301_153000123.jpg"]["captured_at_source"], "filename")
        self.assertEqual(times["IMG_0001.jpg"]["captured_precision"], "day")
        self.assertEqual((times["cam360.jpg"]["gps_lat"], times["cam360.jpg"]["gps_null_island"]), (None, 1))

        import_wanderings(c, self.track)
        with runs.run(c, "tz", tz.ALGO) as r:
            r.stats = tz.estimate(c)
            c.commit()
        self.assertEqual(r.stats["no_offset"], 0)  # file-name and 360 photos get offsets from neighbors

        grouped = group_all(c)
        self.assertEqual(grouped["untimed_photos"], 1)
        self.assertGreaterEqual(grouped["home_periods"], 1)
        trip = c.execute("SELECT name, days FROM trips").fetchall()
        self.assertEqual(len(trip), 1)
        self.assertTrue(trip[0]["name"].startswith("Kyoto") and trip[0]["name"].endswith("· Japan"), trip[0]["name"])
        self.assertEqual(trip[0]["days"], 1)
        home_photo_trips = c.execute(
            "SELECT COUNT(*) FROM trip_visits tv JOIN visit_media vm ON vm.visit_id = tv.visit_id "
            "JOIN media_items m ON m.id = vm.media_id WHERE m.rel_path LIKE '%home.jpg'").fetchone()[0]
        self.assertEqual(home_photo_trips, 0)

        derive_stays(c)
        ids = self._model_output()
        cands = places.build_candidates(c)
        self.assertEqual(cands["signage_candidates"], 1)
        corr = correlate(c)
        self.assertGreaterEqual(corr["visits_matched_to_stay"], 1)
        rec = reconcile_all(c)
        lunch_visit = c.execute("SELECT visit_id FROM visit_media WHERE media_id = ?", (ids["sign.jpg"],)).fetchone()[0]
        res = c.execute("SELECT r.status, p.name FROM visit_resolutions r JOIN places p ON p.id = r.top_place_id "
                        "WHERE r.visit_id = ?", (lunch_visit,)).fetchone()
        self.assertEqual(tuple(res), ("candidate-strong", "Synth Eel"))
        self.assertEqual(rec["candidate-strong"], 1)

        answer = ask(c, "where did I have eel in Kyoto?")
        self.assertEqual(answer["status"], "answered")
        card = answer["results"][0]
        self.assertEqual((card["visit_id"], card["place"]["name"]), (lunch_visit, "Synth Eel"))
        self.assertIn("grilled eel rice bowl", [d["name"] for d in card["dishes"]])
        completed = c.execute("SELECT stage,stats_json FROM runs WHERE status = 'ok' ORDER BY id").fetchall()
        self.assertEqual([r["stage"] for r in completed],
                         ["tz", "group", "stays", "candidates", "correlate", "reconcile"])
        self.assertEqual(json.loads(dict(completed)["correlate"]), corr)


if __name__ == "__main__":
    unittest.main()
