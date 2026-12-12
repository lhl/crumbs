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


class IdentityTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def result(self):
        stats = place_links.build(self.c)
        rows = self.c.execute("SELECT state, basis, names_agree FROM current_place_links ORDER BY place_id")
        pairs = [tuple(row) for row in rows]
        self.assertEqual(sum(stats["pairs"].values()), len(pairs))
        return pairs

    def branch(self):
        with self.c:
            self.c.execute("INSERT INTO places(id,external_id,name,lat,lon,source) VALUES "
                           "(2,'second','Synthetic BBQ',35.0123,135.7681,'synthetic')")

    def test_near_identity_survives_name_change_but_expires_on_edits(self):
        attribute(self.c, source())
        add(self.c, name="Synthetic Lantern")
        self.assertEqual(self.result(), [("linked", "provider-id", 0)])
        add(self.c, key="two", lat=36)
        self.assertFalse(list(self.c.execute("SELECT * FROM current_place_links")))
        self.assertEqual(self.result(), [("conflict", "provider-id", 0)])
        add(self.c, key="two", lat=None)
        self.assertEqual(self.result(), [("unlocated", "provider-id", 0)])
        add(self.c, key="two")
        self.assertEqual(self.result(), [("linked", "provider-id", 0)])
        attribute(self.c, source("new"))
        self.assertFalse(list(self.c.execute("SELECT * FROM current_place_links")))
        self.assertEqual(self.result(), [])  # Inconsistent names cannot suggest a match.

    def test_many_credits_in_either_direction_block_linking(self):
        add(self.c)
        attribute(self.c, source(), source("b"))
        self.assertEqual(self.result(), [("ambiguous", "provider-id", 1)])
        attribute(self.c, source())
        self.branch()
        attribute(self.c, source(), pid=2)
        self.assertEqual(self.result(), [("ambiguous", "provider-id", 1)] * 2)

    def test_names_remain_hints_and_keep_all_nearby_competitors(self):
        add(self.c)
        self.assertEqual(self.result(), [("suggested", "name", 1)])
        add(self.c, name="SyntheticBBQ")
        self.assertEqual(self.result(), [("suggested", "compact", 0)])
        self.branch()  # Second plausible branch in the wider ambiguity window.
        self.assertFalse(list(self.c.execute("SELECT * FROM current_place_links")))
        self.assertEqual(self.result(), [("ambiguous", "compact", 0)] * 2)

    def test_competing_venue_and_another_source_id(self):
        add(self.c)
        add(self.c, key="two", venue="b")
        self.assertEqual(self.result(), [("ambiguous", "name", 1)] * 2)
        attribute(self.c, source("other"))
        self.assertEqual(self.result(), [("conflict", "name", 1)] * 2)

    def test_generic_number_or_distant_name_cannot_suggest(self):
        for name in ("Cafe", "寿司", "99999"):
            self.c.execute("UPDATE places SET name=?", (name,))
            add(self.c, name=name)
            self.assertEqual(self.result(), [])
        add(self.c, lat=35.0123)
        self.assertEqual(self.result(), [])
