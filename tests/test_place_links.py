"""Venue attribution checks with synthetic imports and invented identifiers."""
import json
from unittest import TestCase

from crumbs import checkins, place_links
from test_checkins import add, fixture


def attribute(conn, *records, pid=1):
    conn.execute("UPDATE places SET source='overture' WHERE id=?", (pid,))
    iid = conn.execute("INSERT INTO source_imports(kind, scope, source_ref) "
                       "VALUES ('overture', 'test', 'synthetic')").lastrowid
    conn.execute("INSERT INTO place_sources VALUES(?,?,?)",
                 (pid, iid, json.dumps({"sources": records})))
    conn.commit()


def source(key="a", field: str | None = ""):
    return {"dataset": "Foursquare", "property": field, "record_id": key}


class OverlapTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def test_only_latest_whole_feature_sources_contribute(self):
        attribute(self.c, source(), source("b", None), source("c", "/name"), None)
        self.assertEqual(place_links.source_ids(self.c), {"a": {1}, "b": {1}})
        attribute(self.c, {"dataset": "Other", "record_id": "a"})
        self.assertEqual(place_links.source_ids(self.c), {})

    def test_shared_id_is_diagnostic_even_when_names_disagree(self):
        add(self.c, name="Synthetic Lantern")
        add(self.c, "two", when="2025-11-25 03:15:00")
        before = checkins.evaluate(self.c)
        attribute(self.c, source())
        after = checkins.evaluate(self.c)
        for key in ("all", "food"):
            self.assertEqual(before[key], after[key])
            groups = after["provider_overlap"][key]
            self.assertEqual(groups["with_shared_id"]["references"], 1)
            self.assertEqual(groups["with_shared_id"]["top1_agreement"], 0)
            self.assertEqual(groups["without_shared_id"]["with_candidates"], 0)
            self.assertEqual(groups["without_shared_id"]["references"], 1)
