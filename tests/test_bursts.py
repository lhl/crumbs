"""Conservative, reversible grouping on synthetic photos."""
from datetime import datetime, timedelta
import math
from unittest import TestCase
from unittest.mock import patch

from crumbs import bursts, config, descriptions, group, moments, photo_search
from test_group import Store
from test_similarity import put


class BurstTests(TestCase):
    def setUp(self):
        self.store = Store()
        self.c = self.store.c
        self.addCleanup(self.c.close)
        self.search = photo_search.PhotoSearch()

    def photo(self, seconds, angle: float = 0, offset=540):
        instant = datetime(2025, 1, 1, 12) + timedelta(seconds=seconds)
        mid = self.store.photo(str(instant), offset=offset)
        put(self.c, mid, math.cos(angle), math.sin(angle))
        self.c.execute("""INSERT INTO classifications(media_id,model,checkpoint,labels_json)
                          VALUES (?,?,'test','{"category":"trip"}')""", (mid, config.LOCAL_MODEL))
        return mid

    def results(self, q="", offset=0):
        return self.search.read(self.c, {"grouped": ["1"], "q": [q], "offset": [str(offset)]})

    def test_filter_and_page_after_grouping_preserve_all_matches(self):
        for sec, angle in [(0, 0), (1, 0.08), (60, 0.16), (61, 0.16)]:
            self.photo(sec, angle)
        group.group_all(self.c)
        with patch.object(bursts, "find", wraps=bursts.find) as find:
            self.assertEqual(self.search.read(self.c, {})["total"], 4)
            find.assert_not_called()
            with patch.object(photo_search, "PAGE", 1):
                first = self.results()
                self.assertEqual((first["matched"], first["total"], first["next"]), (4, 2, 1))
                self.assertEqual(first["items"][0]["media_id"], 4)
                page = self.results(offset=first["next"])
                self.assertEqual(page["previous"], 0)
                item, = page["items"]
                self.assertEqual(item["media_id"], 2)
                self.assertAlmostEqual(item["burst"]["minimum"], math.cos(0.16), places=5)
                self.assertEqual([p["media_id"] for p in item["burst"]["photos"]], [1, 2, 3])
            subset = self.results("12:00")
            self.assertEqual(subset["matched"], 2)
            self.assertEqual([i["media_id"] for i in subset["items"]], [2, 1])
            self.assertTrue(all("burst" not in i for i in subset["items"]))
            find.assert_called_once()

    def test_all_pairs_required_and_pixel_count_breaks_ties(self):
        for i in range(3):
            self.photo(i, i * 0.15)
        self.c.execute("UPDATE media_items SET width=500,height=300 WHERE id=2")
        group.group_all(self.c)
        moments.build(self.c)
        item = self.results()["items"][-1]
        self.assertEqual(item["media_id"], 2)
        self.assertEqual([p["media_id"] for p in item["burst"]["photos"]], [1, 2])
        self.c.execute("UPDATE media_items SET width=500,height=300 WHERE id=1")
        self.assertEqual(self.results()["items"][-1]["media_id"], 1)

    def test_group_keeps_the_actual_live_photo_even_when_the_cover_differs(self):
        self.photo(0)
        self.photo(1)
        group.group_all(self.c)
        cover = self.results()["items"][0]["media_id"]
        still = 3 - cover
        c = self.c
        c.execute("INSERT INTO source_imports(id,kind,scope,source_ref) VALUES (2,'videos','test','test')")
        c.execute("""INSERT INTO videos(content_hash,source_path,import_id,width,height,time_source,asset_key)
                     VALUES ('synthetic-clip','fixture',2,80,64,'none','shared')""")
        c.execute("INSERT INTO photo_asset_keys VALUES (?,'shared')", (still,))
        result, = self.results()["items"]
        self.assertEqual(result["media_id"], cover)
        self.assertEqual(result["paired_videos"][0]["paired_photo"]["media_id"], still)
        c.execute("DELETE FROM videos")
        self.assertNotIn("paired_videos", self.results()["items"][0])

    def test_evidence_label_and_vector_changes_refuse_to_fold(self):
        self.photo(0)
        self.photo(1)
        group.group_all(self.c)
        self.assertEqual(self.results()["total"], 1)
        self.c.execute("INSERT INTO labels(media_id,field,value) VALUES(2,'category','trip')")
        self.assertEqual(self.results()["total"], 2)
        self.c.execute("DELETE FROM labels")
        self.assertEqual(self.results()["total"], 1)
        for vector in ((0, 0), (1, float("nan")), (1, 0, 0), (0, 1)):
            put(self.c, 1, *vector)
            self.assertEqual(self.results()["total"], 2)
        self.c.execute("UPDATE embeddings SET vector=x'1234' WHERE media_id=1")
        self.assertEqual(self.results()["total"], 2)
        put(self.c, 1, 1, 0)
        self.assertEqual(self.results()["total"], 1)
        self.c.execute("UPDATE embeddings SET model='other' WHERE media_id=1")
        self.assertEqual(self.results()["total"], 2)
        put(self.c, 1, 1, 0)
        self.c.execute("""INSERT INTO extractions(media_id,model,checkpoint,data_json)
                          VALUES (1,?,'test','{"visible_text":"Tea"}')""", (config.LOCAL_MODEL,))
        self.assertEqual(self.results()["total"], 2)
        self.c.execute("DELETE FROM extractions")
        self.assertEqual(self.results()["total"], 1)
        self.c.execute("UPDATE classifications SET labels_json=? WHERE media_id=1", ('{"category":"food"}',))
        self.assertEqual(self.results()["total"], 2)
        self.c.execute("UPDATE classifications SET labels_json=? WHERE media_id=1", ('{"category":"trip"}',))
        run = self.c.execute("INSERT INTO runs(stage,created_by) VALUES ('describe','test')").lastrowid
        self.c.execute("""INSERT INTO photo_descriptions(media_id,model,checkpoint,created_by,data_json,run_id)
                          VALUES (1,?,?,?, '{"caption":"A train"}',?)""", (*descriptions.active_key(), run))
        self.assertEqual(self.results()["total"], 2)
        self.c.execute("DELETE FROM photo_descriptions")
        self.assertEqual(self.results()["total"], 1)
        self.c.execute("DELETE FROM visit_media WHERE media_id=1")
        self.assertEqual(self.results()["total"], 2)

    def test_streamed_moment_and_boundaries(self):
        for i in range(265):
            self.photo(0)
        self.photo(1300)
        self.photo(1301, offset=480)
        group.group_all(self.c)
        with patch.object(bursts, "MAX_FRAMES", 30):
            found = list(bursts.find(self.c, descriptions.active_key()))
        self.assertEqual([len(g.media) for g in found], [30] * 8 + [25])
        self.assertEqual([i for g in found for i in g.media], list(range(1, 266)))
