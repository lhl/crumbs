"""Deterministic cross-language probes. Tests use no real encoders or downloads."""
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from crumbs import text_encoder as local, text_eval as probes


class TextEvaluationTests(TestCase):
    def test_real_targets_must_exist_queries_count_once_and_outputs_are_aggregate(self):
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("CREATE TABLE current_extraction(data_json TEXT)")
        for term in ("ＥＥＬ", " eel ", "鰻", "うなぎ", "invented-secret"):
            c.execute("INSERT INTO current_extraction VALUES (?)",
                      (json.dumps({"dish_candidates": [{"name": term}]}),))
        encoder = Mock()
        vectors = {"eel": [1, 0], "unagi": [1, 0], "鰻": [0, 1], "うなぎ": [0, 1], "invented-secret": [-1, 0]}
        encoder.encode.side_effect = lambda words, **kw: np.array([vectors[w] for w in words])
        before = c.total_changes
        stats = probes.archive(c, encoder)
        self.assertEqual(c.total_changes, before)
        self.assertEqual(stats["terms"], 4)
        self.assertEqual(stats["ranked"]["queries"], 4)
        self.assertEqual(stats["ranked"]["top1"], 0)
        self.assertEqual(stats["ranked"]["top5"], 4)
        self.assertGreater(stats["nonliteral"]["top1"], stats["ranked"]["top1"])
        self.assertNotIn("invented-secret", str(stats))
        c.execute("DELETE FROM current_extraction")
        empty = probes.archive(c, encoder)
        self.assertEqual(empty["ranked"]["queries"], 0)
        self.assertIsNone(empty["ranked"]["median_rank"])
        self.assertEqual(encoder.encode.call_count, 2)

    def test_synthetic_pairs_are_distinct_and_nonliteral(self):
        left, right = zip(*probes.PAIRS)
        self.assertEqual(len(set(left)), 48)
        self.assertEqual(len(set(right)), 48)
        for a, b in probes.PAIRS + probes.MORE:
            self.assertFalse(all(w in b for w in a.split()))
            self.assertFalse(all(w in a for w in b.split()))

    def test_only_existing_local_directories_and_redacted_errors(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, CRUMBS_TEXT_MODEL=str(root)))
        torch, lib = Mock(), Mock()
        torch.cpu.get_capabilities.return_value = {}
        with patch.object(local, "import_module", side_effect=[torch, lib]) as imports:
            with self.assertRaisesRegex(ValueError, "local"):
                local.Encoder()
            imports.assert_not_called()
            for name in ("model.safetensors", "modules.json", "tokenizer.json"):
                (root / name).touch()
            model = lib.SentenceTransformer.return_value
            model.encode_query.return_value = [[3, 4]]
            model.encode_document.side_effect = RuntimeError("private text")
            encoder = local.Encoder()
            options = lib.SentenceTransformer.call_args.kwargs
            self.assertTrue(options["local_files_only"])
            self.assertTrue(options["model_kwargs"]["use_safetensors"])
            self.assertFalse(options["trust_remote_code"])
            self.assertEqual(options["device"], "cpu")
            np.testing.assert_allclose(encoder.encode(["phrase"], query=True), [[0.6, 0.8]])
            with self.assertRaisesRegex(ValueError, "encoding failed") as cm:
                encoder.encode(["private text"])
            self.assertNotIn("private", str(cm.exception))

    def test_empty_nonfinite_and_wrong_shapes_are_invalid(self):
        for vectors in ([], [[]], [[0]], [[1], [1]], [1, 2], [[float("nan")]], [[float("inf")]]):
            with self.subTest(vectors=vectors), self.assertRaises(ValueError):
                local.normalize(vectors, 1)
