"""Public-safe local Overture slicing examples, including disputed cell edges."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from io import StringIO
import json
from pathlib import Path
import struct
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from crumbs import cli, config, db, place_import, place_slice, places
from test_places import _store


@skipUnless(find_spec("duckdb"), "install .[places]")
class SliceTests(TestCase):
    def setUp(self):
        self.c = _store()
        self.addCleanup(self.c.close)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dest = self.root / "local"
        # One 0.01 degree cell around the origin of this synthetic selection.
        self.c.execute("UPDATE media_items SET gps_lat=0.005,gps_lon=0.005")
        self.c.execute("UPDATE visits SET center_lat=0.005,center_lon=0.005")
        self.c.commit()
        self.assertEqual(place_slice.selection(self.c), {(0, 0)})

    def shard(self, name, *points):
        import duckdb

        path = self.root / name
        with duckdb.connect() as d:
            d.execute("CREATE TABLE examples(id VARCHAR,geometry BLOB)")
            d.executemany("INSERT INTO examples VALUES (?,?)", [(str(i), point) for i, point in enumerate(points)])
            d.sql("""SELECT id, geometry,
                     {'xmin':0.00999,'xmax':0.01003,'ymin':0.005,'ymax':0.005} AS bbox,
                     {'primary':'Example '||id, 'common':map(['en'],['Sample'])} AS names,
                     {'primary':'cafe','hierarchy':['food_and_drink','cafe']} AS taxonomy,
                     'cafe' AS basic_category, [{'dataset':'synthetic'}] AS sources FROM examples"""
                  ).write_parquet(str(path))
        return path

    def test_exact_coordinates_credits_replay_and_explicit_coverage(self):
        source = self.shard("first.parquet", struct.pack("<BIdd", 1, 1, .0099999, .005),
                            struct.pack(">BIdd", 0, 1, .01, .005), struct.pack(">BIdd", 0, 1, .0099998, .005))
        self.assertEqual(place_slice.slice_places(self.c, self.dest, [source, source]),
                         {"cells": 1, "files": 1, "points": 2, "radius_m": 510})
        place_slice.slice_places(self.c, self.dest, [source])
        path, = self.dest.glob("*.parquet")
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o700)
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in self.dest.iterdir()))
        self.assertEqual(self.c.execute("SELECT count(*) FROM places").fetchone()[0], 0)
        self.assertEqual(self.c.execute("SELECT count(*) FROM place_fetch_cells").fetchone()[0], 0)
        result = place_import.import_places(self.c, [path], self.dest / place_slice.MANIFEST)
        self.assertEqual((result["read"], result["covered_cells"]), (2, 1))
        self.assertEqual({r[0] for r in self.c.execute("SELECT external_id FROM places")},
                         {"overture:0", "overture:2"})
        self.assertEqual(self.c.execute("SELECT places_found FROM place_fetch_cells").fetchone()[0], 2)
        credit = self.c.execute("SELECT attribution_json FROM place_sources").fetchone()[0]
        self.assertEqual(json.loads(credit)["sources"], [{"dataset": "synthetic"}])

    def test_new_shard_requires_same_selection_and_never_replaces_output(self):
        source = self.shard("first.parquet", struct.pack("<BIdd", 1, 1, .01, .005))
        self.assertEqual(place_slice.slice_places(self.c, self.dest, [source])["points"], 0)
        path, = self.dest.glob("*.parquet")
        self.assertEqual(list(place_import.overture_rows(path)), [])
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Different selection"):
            place_slice.slice_places(self.c, self.dest, [source])
        self.assertEqual(path.read_bytes(), b"changed")
        self.c.execute("UPDATE visits SET center_lon=0.02")
        with self.assertRaisesRegex(ValueError, "Different selection"):
            place_slice.slice_places(self.c, self.dest, [self.shard("another.parquet", b"invalid")])
        self.assertEqual(len(list(self.dest.iterdir())), 2)

    def test_invalid_or_changed_file_leaves_no_publication(self):
        good = self.shard("good.parquet", struct.pack("<BIdd", 1, 1, 0., 0.))
        for i, point in enumerate((None, b"bad", struct.pack("<BIdd", 1, 1, float("nan"), 0.),
                                   struct.pack("<BIdd", 1, 3, 0., 0.))):
            bad = self.shard(f"bad-{i}.parquet", point)
            with self.assertRaisesRegex(ValueError, "WKB"):
                place_slice.slice_places(self.c, self.dest, [good, bad])
            self.assertEqual(list(self.dest.iterdir()), [])
        with patch.object(place_slice, "_version", side_effect=[1, 2]), self.assertRaisesRegex(ValueError, "changed"):
            place_slice.slice_places(self.c, self.dest, [good])
        self.assertEqual(list(self.dest.iterdir()), [])
        self.dest.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "private directory"):
            place_slice.slice_places(self.c, self.dest, [good])

    def test_poles_and_date_line(self):
        self.c.execute("UPDATE media_items SET gps_lat=0,gps_lon=179.9999")
        cells = place_slice.selection(self.c)
        self.assertIn(places.cell_of(.001, 180.), cells)
        self.assertIn(places.cell_of(.001, -179.9999), cells)
        self.assertIn(places.cell_of(.001, 179.9999), cells)
        self.assertEqual(places.cell_of(90., 180.), (8999, -18000))
        self.c.execute("UPDATE media_items SET gps_lat=NULL")
        self.c.execute("UPDATE visits SET center_lat=NULL")
        with self.assertRaisesRegex(ValueError, "No geotagged"):
            place_slice.selection(self.c)

    def test_cli_hides_file_errors(self):
        with patch.object(config, "DB_PATH", self.root / "test.db"):
            saved = db.connect(config.DB_PATH)
            self.c.backup(saved)
            saved.close()
            source = self.shard("private.parquet", struct.pack("<BIdd", 1, 1, .005, .005))
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(["slice-places", str(self.dest), str(source)]), 0)
            self.assertEqual(json.loads(out.getvalue())["points"], 1)
            source.write_bytes(b"private")
            err = StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit):
                cli.main(["slice-places", str(self.dest), str(source)])
            self.assertIn("Could not slice", err.getvalue())
            self.assertNotIn("private.parquet", err.getvalue())
