"""Pipeline planning over synthetic observations and model responses."""
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

from crumbs import config, db, pipeline
from test_ask_review import build_store


class PipelineTests(TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        db.init_schema(self.c)
        build_store(self.c)
        self.addCleanup(self.c.close)
        model = patch.object(config, "DINOV3_MODEL", "")
        model.start()
        self.addCleanup(model.stop)

    def test_noop_then_only_affected_stages(self):
        c = self.c
        expected = ["tz", "group", "moments", "stays", "segments", "correlate", "place-links", "candidates", "reconcile"]
        self.assertEqual(pipeline.status(c)["stale"], expected)
        with patch("crumbs.classify.classify_one", side_effect=AssertionError("reused previous checkpoint")):
            self.assertEqual(list(pipeline.run(c)), expected)
            self.assertEqual(pipeline.run(c), {})
        c.execute("UPDATE places SET name='Another Cafe'")
        c.commit()
        self.assertEqual(pipeline.status(c)["stale"], ["place-links", "candidates", "reconcile"])
        self.assertEqual(list(pipeline.run(c)), ["place-links", "candidates", "reconcile"])
        c.execute("INSERT INTO checkin_observations(provider,external_id,checked_utc,import_id) "
                  "VALUES ('synthetic','example','2025-11-24 03:00:00',1)")
        c.commit()
        self.assertEqual(list(pipeline.run(c)), ["place-links", "reconcile"])
        c.execute("UPDATE media_items SET captured_local='2026-01-20 12:00:00' WHERE id=1")
        c.commit()
        self.assertEqual(list(pipeline.run(c)), [s for s in expected if s not in ("stays", "place-links")])
        self.assertEqual(pipeline.status(c)["stale"], [])

    def test_offline_and_restart_after_outage(self):
        c = self.c
        c.execute("DELETE FROM classifications")
        c.execute("DELETE FROM extractions")
        c.commit()
        with patch("crumbs.classify.classify_one", side_effect=URLError("offline")) as offline:
            pipeline.run(c, inference=False)
            offline.assert_not_called()
            with self.assertRaisesRegex(ValueError, "classify incomplete"):
                pipeline.run(c, workers=1)
            self.assertEqual(offline.call_count, 1)
        self.assertEqual(pipeline.status(c)["unfinished_runs"][0]["stage"], "classify")
        item = {"parsed": {"category": "food"}, "raw": {}, "content": ""}
        evidence = {"parsed": {"visible_text": "Synthetic"}, "content": ""}
        with patch("crumbs.classify.classify_one", return_value=item), \
                patch("crumbs.extract.extract_one", side_effect=[evidence, URLError("offline")]):
            with self.assertRaisesRegex(ValueError, "extract incomplete"):
                pipeline.run(c, workers=1)
        self.assertEqual(pipeline.status(c)["pending"]["extract"], 2)
        with patch("crumbs.extract.extract_one", return_value=evidence) as retry:
            self.assertEqual(list(pipeline.run(c)), ["extract", "candidates", "reconcile"])
            self.assertEqual(retry.call_count, 2)
        self.assertEqual(pipeline.status(c)["unfinished_runs"], [])
        self.assertEqual(pipeline.run(c), {})

    def test_transactional_invalidation_and_no_hidden_imports(self):
        pipeline.run(self.c)
        self.c.execute("UPDATE classifications SET labels_json=?", (json.dumps({"category":"trip"}),))
        self.c.rollback()
        self.assertEqual(pipeline.status(self.c)["stale"], [])
        self.assertEqual(pipeline.run(self.c), {})
