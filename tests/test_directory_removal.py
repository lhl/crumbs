"""Withdraw synthetic place files without losing evidence that belongs to other sources."""

import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from crumbs import pipeline, place_import, places
from crumbs.sources import removal
from test_places import _store


def row(uid, name, lat=35.0045):
    return (uid, name, "cafe", None, lat, 135.0045, [name + " alias"], "food", {"version": name})


class DirectoryRemovalTests(TestCase):
    def setUp(self):
        self.c = _store()
        self.c.execute("PRAGMA foreign_keys=ON")
        self.addCleanup(self.c.close)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cells = self.root / "cells.csv"
        self.cells.write_text("i,j\n3500,13500\n")

    def add(self, filename, *listings, manifest=False):
        path = self.root / filename
        path.write_text(filename)
        reader = "osm_rows" if filename.endswith(".osm") else "overture_rows"
        with patch.object(place_import, reader, return_value=listings):
            place_import.import_places(self.c, [path], self.cells if manifest else None)

    def withdraw(self, i):
        plan = removal.remove(self.c, i)
        self.assertFalse(plan["blocked"])
        removal.remove(self.c, i, plan["confirmation"])
        self.assertEqual(pipeline.stale_stages(self.c), [])
        self.assertIsNone(self.c.execute("PRAGMA foreign_key_check").fetchone())
        return plan["effects"]

    def test_restore_only_preceding_fields_and_reserve_deleted_ids(self):
        self.add("first.parquet", row("one", "First", 35.3))
        self.add("new.parquet", row("one", "Second"), row("two", "Other"))
        pipeline.run(self.c, inference=False)
        self.assertGreater(self.c.execute("SELECT count(*) FROM visit_place_candidates").fetchone()[0], 0)
        with self.c:
            self.c.execute("DELETE FROM place_snapshots")  # Simulate an earlier schema.
        plan = removal.remove(self.c, 3)
        self.assertNotIn("confirmation", plan)
        self.assertEqual(plan["effects"]["missing_fields_batches"], [2])
        self.add("first.parquet", row("one", "First", 35.3))
        effects = self.withdraw(3)
        self.assertEqual((effects["listings_removed"], effects["listings_restored"]), (1, 1))
        place, = self.c.execute("SELECT id,name,source,names_json FROM places")
        self.assertEqual(tuple(place), (1, "First", "overture", '["First alias"]'))
        self.assertEqual(places.nearby(self.c, 35.3, 135.0045, 100)[0]["id"], 1)
        self.assertFalse(self.c.execute("SELECT 1 FROM place_snapshots").fetchone())
        self.assertFalse(self.c.execute("SELECT 1 FROM visit_place_candidates").fetchone())
        self.add("new.parquet", row("two", "Other"))
        self.assertEqual(self.c.execute("SELECT max(id) FROM places").fetchone()[0], 3)

    def test_intermediate_credit_cannot_reappear_after_withdrawal(self):
        for name in ("First", "Middle", "Newest"):
            self.add(name + ".parquet", row("one", name))
        pipeline.run(self.c, inference=False)
        self.assertEqual(self.withdraw(3)["may_rebuild"], ["place-links"])
        self.assertEqual(self.c.execute("SELECT name FROM places").fetchone()[0], "Newest")
        self.assertEqual(self.withdraw(4)["listings_restored"], 1)
        self.assertEqual(self.c.execute("SELECT name FROM places").fetchone()[0], "First")
        self.assertEqual(self.withdraw(2)["listings_removed"], 1)

    def test_empty_file_invalidates_joint_manifest_and_only_legacy_same_provider(self):
        self.add("first.parquet", row("one", "First"), manifest=True)
        self.add("empty.parquet")
        self.add("other.osm", manifest=True)
        with self.c:
            self.c.execute("""INSERT INTO place_fetch_cells(cell,source,places_found,batches_json)
                 VALUES ('1:2','overture',1,'[2,3]'),('1:3','overture',0,NULL),('1:4','osm-extract',0,NULL)""")
        pipeline.run(self.c, inference=False)
        effects = self.withdraw(3)
        self.assertEqual((effects["coverage_cells_invalidated"], effects["legacy_coverage"]), (2, 1))
        self.assertEqual(effects["may_rebuild"], ["candidates", "reconcile"])
        self.assertEqual(dict(self.c.execute("SELECT source,count(*) FROM place_fetch_cells GROUP BY source")),
                         {"overture": 1, "osm-extract": 2})

    def test_owner_supplied_name_protects_the_asked_place_even_on_restore(self):
        self.add("first.parquet", row("one", "First"))
        self.add("new.parquet", row("one", "Second"))
        with self.c:
            self.c.execute("""INSERT INTO corrections(media_ids_json,status,answer_json)
                    VALUES ('[1]','named','{"asked_place_id":1,"name":"My Cafe"}')""")
        self.assertNotIn("confirmation", removal.remove(self.c, 3))
        self.assertFalse(removal.remove(self.c, 2)["blocked"])
        with self.c:
            self.c.execute("DELETE FROM corrections")
            self.c.execute("""INSERT INTO visit_place_candidates
                (visit_id,place_id,distance_m,evidence,score,created_by)
                SELECT id,1,0,'user',1,'user' FROM visits""")
        self.assertNotIn("confirmation", removal.remove(self.c, 3))

    def test_online_source_kept_when_fetched_before_or_after_an_extract(self):
        def fetch():
            online = {"external_id": "osm:node/1", "name": "Online", "kind": "cafe", "cuisine": None,
                      "lat": 35.0045, "lon": 135.0045, "names": ["Online alias"]}
            places.fetch_places(self.c, pause_s=0, fetcher=lambda *_: [online])
        self.add("file.osm", row("osm:node/1", "Offline"))
        fetch()
        self.assertEqual(self.c.execute("SELECT name FROM places").fetchone()[0], "Offline")
        self.assertEqual(self.withdraw(2)["listings_restored"], 1)
        self.add("file.osm", row("osm:node/1", "Offline"))
        self.assertEqual(self.withdraw(3)["listings_restored"], 1)
        place, = self.c.execute("SELECT id,name,source,names_json FROM places")
        self.assertEqual(tuple(place), (1, "Online", "osm-overpass", '["Online alias"]'))
        self.assertEqual(places.needed_cells(self.c)[1], set())
