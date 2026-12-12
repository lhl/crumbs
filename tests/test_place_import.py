"""Generated point data only. Optional readers run with the places extra."""
from importlib.util import find_spec
import json
from pathlib import Path
import struct
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from crumbs import place_import, places
from test_places import _store


class PlaceImportTests(TestCase):
    def setUp(self):
        self.c = _store()
        self.addCleanup(self.c.close)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_rtree_moves_deletes_dateline_and_distance(self):
        self.c.execute("INSERT INTO places (external_id,name,lat,lon,source) VALUES "
                       "('fake:1','Synthetic Grill',0,-179.999,'synthetic')")
        self.assertEqual(len(places.nearby(self.c, 0, 179.999, 230)), 1)
        self.assertEqual(places.nearby(self.c, 0, 179.999, 200), [])
        self.c.execute("UPDATE places SET lat=0.002697, lon=0")
        self.assertEqual(len(places.nearby(self.c, 0, 0, 300)), 1)
        self.assertEqual(places.nearby(self.c, 0, 179.999, 300), [])
        self.c.execute("DELETE FROM places")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM place_bounds").fetchone()[0], 0)

    @patch("crumbs.place_import.overture_rows")
    def test_replay_backfills_sources_without_reverting_a_later_snapshot(self, read):
        first = self.root / "first.parquet"
        later = self.root / "later.parquet"
        first.write_bytes(b"earlier")
        later.write_bytes(b"later")

        def record(key, name):
            return (key, name, "cafe", None, 0, 0, [], "food", {"version": name})

        original = record("one", "Synthetic Cafe")
        read.return_value = [original]
        place_import.import_places(self.c, [first])
        read.return_value = [record("one", "Synthetic Brew"), record("two", "Synthetic Garden")]
        self.assertEqual(place_import.import_places(self.c, [later])["updated"], 1)
        previous = self.c.execute("SELECT name,source FROM place_snapshots").fetchone()
        self.assertEqual(tuple(previous), ("Synthetic Cafe", "overture"))
        self.c.execute("DELETE FROM place_snapshots")  # pre-snapshot archive
        read.return_value = [original, record("two", "Synthetic Green"), record("three", "Synthetic Tree")]
        stats = place_import.import_places(self.c, [first])
        self.assertEqual((stats["new"], stats["updated"]), (1, 0))
        self.assertEqual([r[0] for r in self.c.execute("SELECT name FROM places ORDER BY id")],
                         ["Synthetic Brew", "Synthetic Garden", "Synthetic Tree"])
        self.assertEqual(self.c.execute("SELECT count(*) FROM place_sources").fetchone()[0], 5)
        self.assertEqual([r[0] for r in self.c.execute("SELECT name FROM place_snapshots ORDER BY place_id")],
                         ["Synthetic Cafe", "Synthetic Green"])
        before = self.c.total_changes
        place_import.import_places(self.c, [first])
        self.assertEqual(self.c.total_changes, before)

    @patch("crumbs.place_import.osm_rows")
    def test_preserve_prior_uncredited_listing_and_bind_manifest_to_batches(self, read):
        self.c.execute("""INSERT INTO places(external_id,name,kind,lat,lon,source,names_json)
            VALUES('osm:node/1','Old','cafe',35,135,'osm-overpass','["Alias"]')""")
        files = [self.root / name for name in ("one.osm", "two.osm")]
        for f in files:
            f.write_text(f.name)
        manifest = self.root / "cells.csv"
        manifest.write_text("i,j\n1,2\n")
        read.side_effect = lambda f: ([("osm:node/1", "New", "cafe", None, 35, 135, ["Offline"], "food", {})]
                                      if f.name == "one.osm" else [])
        place_import.import_places(self.c, files, manifest)
        row, = self.c.execute("SELECT name,source,batch_id,names_json FROM place_snapshots")
        self.assertEqual(tuple(row), ("Old", "osm-overpass", 0, '["Alias"]'))
        cell, = self.c.execute("SELECT batches_json,places_found FROM place_fetch_cells")
        self.assertEqual((json.loads(cell[0]), cell[1]), ([2, 3], 0))
        changes = self.c.total_changes
        place_import.import_places(self.c, files[::-1], manifest)
        self.assertEqual(self.c.total_changes, changes)
        before = dict(self.c.execute("SELECT * FROM revisions"))
        place_import.import_places(self.c, files[:1], manifest)
        self.assertEqual(self.c.execute("SELECT batches_json FROM place_fetch_cells").fetchone()[0], "[2]")
        after = dict(self.c.execute("SELECT * FROM revisions"))
        self.assertEqual(after["place_fetch_cells"], before["place_fetch_cells"])
        self.assertEqual(after["coverage_attribution"], before["coverage_attribution"] + 1)
        self.c.execute("UPDATE place_fetch_cells SET cell='1:3'")
        self.assertEqual(dict(self.c.execute("SELECT * FROM revisions"))["place_fetch_cells"],
                         before["place_fetch_cells"] + 1)
        online = {"external_id": "osm:node/1", "name": "Other", "kind": "cafe", "cuisine": None,
                  "lat": 35, "lon": 135, "names": ["Online"]}
        places.fetch_places(self.c, pause_s=0, fetcher=lambda *_: [online])
        row, = self.c.execute("SELECT name,names_json,source FROM places")
        self.assertEqual(tuple(row), ("New", '["Offline"]', "osm-extract"))

    @skipUnless(find_spec("osmium"), "install .[places]")
    def test_osm_with_way_alias_and_explicit_coverage(self):
        path = self.root / "tiny.osm"
        path.write_text("""<osm version="0.6">
          <node id="1" lat="35.0044" lon="135.0044"><tag k="name" v="Synth Inn"/>
            <tag k="tourism" v="hotel"/></node>
          <node id="2" lat="35.0046" lon="135.0046"/>
          <way id="9"><nd ref="1"/><nd ref="2"/><tag k="amenity" v="cafe"/>
            <tag k="name" v="Synthetic Brew"/><tag k="alt_name" v="Synthetic Espresso"/></way></osm>""")
        self.assertEqual(place_import.import_places(self.c, [path])["new"], 2)
        required, missing = places.needed_cells(self.c)
        self.assertEqual(required, missing)
        manifest = self.root / "cells.csv"
        manifest.write_text("i,j\n3500,13500\n3500,13501\n")
        result = place_import.import_places(self.c, [path], manifest)
        self.assertEqual((result["new"], result["updated"], result["covered_cells"]), (0, 0, 2))
        changes = self.c.total_changes
        place_import.import_places(self.c, [path], manifest)
        self.assertEqual(self.c.total_changes, changes)
        self.assertFalse(places.needed_cells(self.c)[1])
        self.assertEqual(places.build_candidates(self.c)["candidates"], 1)
        row = self.c.execute("SELECT * FROM places WHERE external_id='osm:way/9'").fetchone()
        self.assertIn("Synthetic Espresso", row["names_json"])
        self.assertAlmostEqual(row["lat"], 35.0045)
        self.assertEqual(self.c.execute("SELECT count(*) FROM place_sources").fetchone()[0], 2)

    @skipUnless(find_spec("duckdb"), "install .[places]")
    def test_overture_destinations_use_primary_category_and_reject_unrelated_services(self):
        import duckdb

        path = self.root / "sectors.parquet"
        with duckdb.connect() as d:
            d.sql("""SELECT cat AS id, ? AS geometry,
                        {'primary':'Example ' || cat, 'common':map(['en'],['Sample'])} AS names,
                        {'primary':cat,'hierarchy':[branch, cat]} AS taxonomy,
                        'synthetic' AS basic_category, [{'dataset':'synthetic'}] AS sources
                    FROM (VALUES ('travel_and_transportation','metro_station'),
                                 ('travel_and_transportation','airport_terminal'),
                                 ('travel_and_transportation','parking'),
                                 ('arts_and_entertainment','museum'),
                                 ('shopping','bookstore'),
                                 ('shopping','pharmacy')) AS t(branch,cat)
                    """, params=[struct.pack("<BIdd", 1, 1, 135.0045, 35.0045)]).write_parquet(str(path))
        self.assertEqual(place_import.import_places(self.c, [path])["read"], 4)
        self.assertEqual([len(places.search_name(self.c, "Example", sector)) for sector in
                          ("transport", "attraction", "shop")], [2, 1, 1])
        self.assertEqual(places.build_candidates(self.c)["candidates"], 0)

    @skipUnless(find_spec("osmium"), "install .[places]")
    def test_osm_destinations_share_a_sector_filter_and_preserve_food_priority(self):
        path = self.root / "sectors.osm"
        path.write_text("""<osm version="0.6">
          <node id="1" lat="35.0045" lon="135.0045"><tag k="name" v="Synthetic Station"/>
            <tag k="railway" v="station"/><tag k="public_transport" v="station"/></node>
          <node id="2" lat="35.0045" lon="135.0045"><tag k="name" v="Synthetic Park"/>
            <tag k="leisure" v="park"/></node>
          <node id="3" lat="35.0045" lon="135.0045"><tag k="name" v="Synthetic Shop"/>
            <tag k="shop" v="books"/></node>
          <node id="4" lat="35.0045" lon="135.0045"><tag k="name" v="Synthetic Cafe"/>
            <tag k="shop" v="books"/><tag k="amenity" v="cafe"/></node>
          <node id="5" lat="35.0045" lon="135.0045"><tag k="name" v="Synthetic Service"/>
            <tag k="amenity" v="parking"/></node></osm>""")
        self.assertEqual(place_import.import_places(self.c, [path])["new"], 4)
        found = places.nearby(self.c, 35.0045, 135.0045, 1, "station", sector="transport")
        self.assertEqual([p["name"] for p in found], ["Synthetic Station"])
        self.assertEqual(places.nearby(self.c, 35.0045, 135.0045, 1, "station", sector="shop"), [])
        self.assertEqual(places.build_candidates(self.c)["candidates"], 1)

    @skipUnless(find_spec("duckdb"), "install .[places]")
    def test_overture_wkb_coordinates_and_rollback(self):
        import duckdb

        path = self.root / "tiny.parquet"
        bad = self.root / "bad.parquet"
        with duckdb.connect() as d:
            for dest, point in [(path, struct.pack(">BIdd", 0, 1, 135.0045, 35.0045)), (bad, b"bad")]:
                d.sql("""SELECT 'fake' AS id, ? AS geometry,
                    {'primary':'Synth Cafe','common':map(['en'],['Synthetic Cafe'])} AS names,
                    {'primary':'cafe','hierarchy':['food_and_drink','cafe']} AS taxonomy,
                    'cafe' AS basic_category, [{'dataset':'synthetic'}] AS sources
                    """, params=[point]).write_parquet(str(dest))
        with self.assertRaisesRegex(ValueError, "WKB"):
            place_import.import_places(self.c, [path, bad])
        self.assertEqual(self.c.execute("SELECT count(*) FROM places").fetchone()[0], 0)
        self.assertEqual(place_import.import_places(self.c, [path])["new"], 1)
        row = places.nearby(self.c, 35.0045, 135.0045, 1)[0]
        self.assertEqual(row["external_id"], "overture:fake")
        self.assertIn("Synthetic Cafe", row["names_json"])
        self.assertIn("synthetic", self.c.execute("SELECT attribution_json FROM place_sources").fetchone()[0])
