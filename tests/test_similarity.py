"""Local cosine search on synthetic features, without a model checkpoint."""
import struct
from unittest import TestCase
from unittest.mock import patch

from crumbs import agent, embed
from test_checkins import fixture


def put(c, mid, *values, model=None):
    c.execute("INSERT OR REPLACE INTO embeddings(media_id,model,dim,vector) VALUES (?,?,?,?)",
              (mid, model or embed.MODEL_LABEL, len(values), struct.pack(f"<{len(values)}f", *values)))


def add_vectors(c):
    with c:
        put(c, 1, 0, 1)
        put(c, 2, 1, 0)
        put(c, 3, 3, 4)


class SimilarTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def test_exact_ranking_and_metadata(self):
        add_vectors(self.c)
        put(self.c, 2, 3, 4, model="different")
        found = embed.similar_photos(self.c, 3)["results"]
        self.assertEqual([(r["media_id"], r["cosine"]) for r in found], [(1, 0.8), (2, 0.6)])
        self.assertEqual(found[0]["category"], "food")
        self.assertEqual(found[0]["visit_id"], 1)
        self.assertEqual(found[0]["offset_min"], 540)
        self.assertNotIn("source_path", found[0])
        self.assertEqual(embed.similarity_report(self.c, 0.7)["pairs"], [(1, 3, 0.8)])
        limited = embed.similarity_report(self.c, 0, pair_limit=1)
        self.assertEqual(limited["pair_count"], 3)
        self.assertEqual(limited["pairs"], [(1, 3, 0.8)])
        put(self.c, 2, 0, 2)
        self.assertEqual(embed.similar_photos(self.c, 3, limit=1)["results"][0]["media_id"], 1)

    def test_empty_invalid_and_mismatched_vectors(self):
        self.assertEqual(embed.similarity_report(self.c)["vectors"], 0)
        with self.assertRaises(LookupError):
            embed.similar_photos(self.c, 1)
        put(self.c, 1, 1, 2)
        put(self.c, 2, 3, 4, 5)
        for v in (0, float("nan"), float("inf")):
            put(self.c, 3, 0, v)
            self.assertEqual(embed.similar_photos(self.c, 1)["results"], [])
            with self.assertRaises(ValueError):
                embed.similar_photos(self.c, 3)
        self.c.execute("UPDATE embeddings SET vector=x'1234' WHERE media_id=3")
        self.assertEqual(embed.similar_photos(self.c, 1)["results"], [])
        self.assertEqual(embed.similarity_report(self.c)["vectors"], 2)
        with self.assertRaises(ValueError):
            embed.similar_photos(self.c, 1, limit=51)

    def test_agent_only_extends_known_photo_evidence(self):
        add_vectors(self.c)
        tools = agent.Tools(self.c)
        self.assertIn("error", tools.call("similar_photos", {"photo_id": 2}))
        tools.find_photos("Synthetic Tea")
        self.assertIn(2, tools.photos)
        result = tools.call("similar_photos", {"photo_id": 2})
        self.assertEqual(result["photos"][0]["photo_id"], 3)
        self.assertIn(3, tools.photos)

    def test_index_reuses_vectors_but_always_reads_current_metadata(self):
        add_vectors(self.c)
        index = embed.SimilarityIndex()
        other = fixture()
        self.addCleanup(other.close)
        with other:
            put(other, 1, 1, 0)
            put(other, 2, 0, 1)
            put(other, 3, 3, 4)
        with patch.object(embed, "_blocks", wraps=embed._blocks) as blocks:
            first = embed.similar_photos(self.c, 3, index=index)["results"][0]
            self.assertEqual(first["media_id"], 1)
            with self.c:
                self.c.execute("DELETE FROM classifications WHERE media_id=1")
            self.assertIsNone(embed.similar_photos(self.c, 3, index=index)["results"][0]["category"])
            tools = agent.Tools(self.c, similarity_index=index)
            tools.find_photos("Synthetic Tea")
            self.assertEqual(tools.call("similar_photos", {"photo_id": 2})["photos"][0]["photo_id"], 3)
            blocks.assert_called_once()
            self.assertEqual(embed.similar_photos(other, 3, index=index)["results"][0]["media_id"], 2)
            self.assertEqual(blocks.call_count, 2)
            with other:
                put(other, 1, 3, 4)
            self.assertEqual(embed.similar_photos(other, 3, index=index)["results"][0]["media_id"], 1)
            self.assertEqual(blocks.call_count, 3)

    def test_rollback_does_not_publish_uncommitted_rows(self):
        add_vectors(self.c)
        index = embed.SimilarityIndex()
        put(self.c, 2, 3, 4)
        self.assertEqual(embed.similar_photos(self.c, 3, index=index)["results"][0]["media_id"], 2)
        self.assertIsNone(index.blocks)
        self.c.rollback()
        with self.c:
            put(self.c, 2, 1, 0)
        self.assertEqual(embed.similar_photos(self.c, 3, index=index)["results"][0]["media_id"], 1)

    def test_streaming_and_indexed_ties_are_stable_across_blocks(self):
        with self.c:
            for i in range(1, 1030):
                if i > 3:
                    self.c.execute("""INSERT INTO media_items(id,content_hash,source_path,rel_path,import_id)
                                      VALUES(?,?,'fixture','synthetic.jpg',1)""", (i, f"extra{i}"))
                put(self.c, i, 0, 1)
        with self.c:
            put(self.c, 1027, 0, 0)
        for mid in (1, 1029):
            expected = embed.similar_photos(self.c, mid, limit=50)
            self.assertEqual([r["media_id"] for r in expected["results"]],
                             [i for i in range(1, 52) if i != mid][:50])
            for size in (0, 1029 * 24):
                index = embed.SimilarityIndex(max_bytes=size)
                self.assertEqual(embed.similar_photos(self.c, mid, limit=50, index=index), expected)
                self.assertEqual(index.blocks is None, not size)
