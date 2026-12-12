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

    def test_bulk_candidate_order_and_scores_match_radius_search(self):
        c = _store()
        self.addCleanup(c.close)
        with c:
            c.executemany("""INSERT INTO places(external_id,name,lat,lon,sector,source) VALUES
                (?,'Paper Bird',?,135.0045,?,'synthetic')""",
                [("a", 35.0055, "food"), ("b", 35.0045, "food"), ("c", 35.00550001, "food"),
                 ("d", 35.0045, "lodging"), ("e", 35.0099, "food")])
        found = places.places_within(c, 35.0045, 135.0045, 300, sectors=("food",))
        self.assertEqual([p["external_id"] for p in found], ["b", "a", "c"])
        for _ in range(2):
            self.assertEqual(places.build_candidates(c)["candidates"], 3)
            rows = c.execute("SELECT place_id,distance_m,score FROM visit_place_candidates ORDER BY id")
            self.assertEqual(list(map(tuple, rows)), [(p["id"], p["distance_m"],
                             round(1 / (1 + p["distance_m"] / 100), 4)) for p in found])


if __name__ == "__main__":
    unittest.main()


class NameMatchTests(unittest.TestCase):
    def test_generic_and_short_names_match_nothing(self):
        from crumbs.names import similarity
        for read in ("cafe", "Bar", "店", "the restaurant", "麺"):
            self.assertEqual(similarity(read, f"{read} Synthetic Lumiere"), 0.0, read)

    def test_normalized_equal_and_contained(self):
        from crumbs.names import similarity
        self.assertEqual(similarity("ＳＹＮＴＨ ＥＥＬ", "Synth-Eel"), 1.0)  # full-width + punctuation
        self.assertEqual(similarity("合成うなぎ 本店", "合成うなぎ"), 1.0)  # branch suffix is generic
        self.assertGreater(similarity("Synthetic Noodles", "Synthetic Noodle"), 0.9)  # plural: ratio
        self.assertLess(similarity("SYNTHJAPAN", "Synthjapanese Ice Ouca"), 0.8)  # word fragment: ratio only
        self.assertEqual(similarity("APPY'S", "Snappy's"), 0.0)
        self.assertEqual(similarity("Synth Eel: Roppongi Hills Tower", "Synth Eel"), 0.85)  # branch suffix
        self.assertEqual(similarity("SYNO", "Grand Syno Hall"), 0.85)  # whole word
        self.assertEqual(similarity("合成麺", "合成麺牛肉家常麵店"), 0.85)  # CJK, 3 of 8
        self.assertEqual(similarity("POLA", "Amapola"), 0.0)  # fragment inside a word
        self.assertEqual(similarity("SYNTH TOWN COFFEE ROASTERS", "Bistro Synth"), 0.0)  # generic + district
        self.assertEqual(similarity("AINA", "Kaiona Cafe"), 0.0)  # too short for a fuzzy ratio
        self.assertLess(similarity("合園排骨", "合軒排骨"), 0.8)  # one of four characters differs: different shop

    def test_alternate_names(self):
        from crumbs.names import alternate_names, best_name
        tags = {"name": "合成うなぎ", "name:en": "Synth Eel", "alt_name": "Synthetic Eel House;SE House", "amenity": "restaurant"}
        alts = alternate_names(tags)
        self.assertEqual(alts, ["Synth Eel", "Synthetic Eel House", "SE House"])
        self.assertEqual(best_name("SYNTH EEL", ["合成うなぎ", *alts]), (1.0, "Synth Eel"))


class SignageTests(unittest.TestCase):
    def test_matches_survive_regroup_and_rerun_incrementally(self):
        from crumbs import signage
        c = _store()
        c.execute("INSERT INTO places (id,external_id,name,kind,lat,lon,source,names_json) VALUES "
                  "(1,'osm:node/1','合成うなぎ','restaurant',35.0046,135.0046,'synthetic','[\"Synth Eel\"]'), "
                  "(2,'osm:node/2','Cafe Synth','cafe',35.0047,135.0047,'synthetic','[]')")
        c.execute("INSERT INTO extractions (media_id,model,checkpoint,data_json) VALUES (1,'muse-glimmer-30b','x',?)",
                  (json.dumps({"place_name_candidates": [{"name": "SYNTH EEL"}, {"name": "cafe"}]}),))
        c.execute("INSERT INTO place_fetch_cells (cell,source,places_found) VALUES (?, 'osm-overpass', 2)",
                  (places.cell_key(places.cell_of(35.0045, 135.0045)),))
        first = places.build_candidates(c)
        self.assertEqual((first["matches"], first["signage_candidates"]), (1, 1))  # 'cafe' is too generic
        group_all(c)  # deletes every candidate ...
        again = places.build_candidates(c)
        self.assertEqual((again["rematched"], again["skipped_unchanged"], again["signage_candidates"]), (0, 1, 1))
        row = c.execute("SELECT evidence, place_id FROM visit_place_candidates WHERE created_by = ?", (signage.ALGO,)).fetchone()
        self.assertEqual(tuple(row), ("signage-text", 1))
        # A new place nearby makes that photo eligible again; a far one does not.
        c.execute("INSERT INTO places (id,external_id,name,lat,lon,source) VALUES (3,'osm:node/3','Far Synth',36.5,136.5,'synthetic')")
        self.assertEqual(places.build_candidates(c)["rematched"], 0)
        c.execute("INSERT INTO places (id,external_id,name,lat,lon,source) VALUES (4,'osm:node/4','Near Synth',35.0044,135.0044,'synthetic')")
        self.assertEqual(places.build_candidates(c)["rematched"], 1)


class LocalityTests(unittest.TestCase):
    def test_new_destinations_stay_out_of_food_matches_including_on_sector_change(self):
        c = _store()
        c.execute("INSERT INTO places (external_id,name,lat,lon,source,sector) VALUES "
                  "('example','Synthetic Gallery',35.0045,135.0045,'synthetic','attraction')")
        c.execute("INSERT INTO extractions (media_id,model,checkpoint,data_json) VALUES (1,'muse-glimmer-30b','x',?)",
                  (json.dumps({"place_name_candidates": [{"name": "Synthetic Gallery"}]}),))
        self.assertEqual(places.build_candidates(c)["matches"], 0)
        c.execute("UPDATE places SET sector='food'")
        self.assertEqual(places.build_candidates(c)["matches"], 1)
        c.execute("UPDATE places SET sector='shop'")
        self.assertEqual(places.build_candidates(c)["matches"], 0)
        self.assertFalse(c.execute("SELECT 1 FROM visit_place_candidates").fetchone())

    def test_a_district_word_shared_by_nearby_places_is_not_a_match(self):
        c = _store()
        for i, name in enumerate(["Hub Synthtown", "Synthtown Noodles", "Grill Synthtown"], start=1):
            c.execute("INSERT INTO places (id,external_id,name,lat,lon,source) VALUES (?,?,?,35.0046,135.0046,'synthetic')",
                      (i, f"osm:node/{i}", name))
        c.execute("INSERT INTO extractions (media_id,model,checkpoint,data_json) VALUES (1,'muse-glimmer-30b','x',?)",
                  (json.dumps({"place_name_candidates": [{"name": "SYNTHTOWN"}, {"name": "Synthtown Noodles"}]}),))
        places.build_candidates(c)
        got = [r[0] for r in c.execute("SELECT p.name FROM photo_place_matches m JOIN places p ON p.id = m.place_id")]
        self.assertEqual(got, ["Synthtown Noodles"])  # the full name still matches
