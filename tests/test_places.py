"""Area-keyed place cache and offline candidates (AUDIT BUG-02 / REF-12), synthetic data only."""
import json
import sqlite3
import unittest

from crumbs import db, places
from synth import finish_photos
from crumbs.group import group_all


def _store():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    c.execute("INSERT INTO source_imports (kind,scope,source_ref) VALUES ('photos','synthetic','synthetic')")
    for mid, ts in ((1, "2025-01-01 12:00:00"), (2, "2025-01-01 12:05:00")):
        c.execute("INSERT INTO media_items (id,content_hash,source_path,rel_path,captured_at,gps_lat,gps_lon,import_id) "
                  "VALUES (?,?,'synthetic','synthetic.jpg',?,35.0045,135.0045,1)", (mid, f"h{mid}", ts))
        c.execute("INSERT INTO classifications (media_id,model,checkpoint,labels_json) VALUES (?,'muse-glimmer-30b','x',?)",
                  (mid, json.dumps({"category": "food"})))
    finish_photos(c, 540)
    c.commit()
    group_all(c)
    return c


class FakeOverpass:
    def __init__(self):
        self.calls = []

    def __call__(self, s, w, n, e):
        self.calls.append((s, w, n, e))
        if s <= 35.0045 <= n and w <= 135.0045 <= e:
            return [{"external_id": "osm:node/1", "name": "Synthetic Noodles", "kind": "restaurant",
                     "cuisine": None, "lat": 35.0046, "lon": 135.0046}]
        return []


class PlaceCacheTests(unittest.TestCase):
    def test_cells_cover_the_circle(self):
        cells = places.cells_around(35.0045, 135.0045, 300)
        self.assertIn(places.cell_of(35.0045, 135.0045), cells)
        self.assertEqual(len(cells), 1)  # 300 m around a cell center stays inside the ~1.1 km cell
        self.assertEqual(len(places.cells_around(35.0001, 135.0001, 300)), 4)  # near a corner

    def test_each_cell_is_fetched_once_and_regroup_needs_no_network(self):
        c = _store()
        fake = FakeOverpass()
        first = places.fetch_places(c, pause_s=0, fetcher=fake)
        self.assertEqual((first["cells_fetched"], first["places_new"]), (1, 1))
        self.assertEqual(places.build_candidates(c)["candidates"], 1)
        group_all(c)  # regroup deletes candidates ...
        self.assertEqual(c.execute("SELECT COUNT(*) FROM visit_place_candidates").fetchone()[0], 0)
        again = places.fetch_places(c, pause_s=0, fetcher=fake)
        self.assertEqual((again["cells_fetched"], again["cells_cached"]), (0, 1))
        self.assertEqual(len(fake.calls), 1)  # ... and rebuilding them is offline
        out = places.build_candidates(c)
        self.assertEqual((out["candidates"], out["visits_in_unfetched_cells"]), (1, 0))

    def test_failed_cell_is_not_marked_fetched(self):
        c = _store()

        def broken(*bbox):
            raise RuntimeError("synthetic outage")
        out = places.fetch_places(c, pause_s=0, fetcher=broken)
        self.assertEqual((out["failed"], out["cells_still_missing"]), (1, 1))
        self.assertEqual(places.needed_cells(c)[1], {places.cell_of(35.0045, 135.0045)})


if __name__ == "__main__":
    unittest.main()
