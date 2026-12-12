"""Owner titles stay out of inferred data and survive only matching photo groups."""
from unittest import TestCase

from crumbs import export_spike, history, lodging, pipeline, trip_names
from crumbs.sources import removal
from test_checkins import fixture
from test_history import add_trip
from test_lodging import add_night


class TripNameTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        add_trip(self.c)
        self.first = trip_names.titles(self.c)[5]

    def edit(self, title, name):
        return trip_names.rename(self.c, title["trip_id"], title["key"], title["revision"], name)

    def test_name_stays_out_of_generated_data_and_protects_photos(self):
        c = self.c
        stages = pipeline.stale_stages(c)
        title = self.edit(self.first, "Plum weekend")
        self.assertEqual(self.edit(title, title["name"]), title)
        with self.assertRaises(trip_names.StaleTrip):
            self.edit(self.first, None)
        self.assertEqual(pipeline.stale_stages(c), stages)
        self.assertEqual(history.read(c, {})["trips"][0]["title"], "Plum weekend")
        self.assertEqual(history.read(c, {"day": ["2025-11-24"]})["stops"][0]["trip"], "Plum weekend")
        self.assertEqual(export_spike.export_geojson(c)["trips"][0]["name"], self.first["name"])
        self.assertEqual(removal.remove(c, 1)["effects"]["named_trips"], 1)
        reset = self.edit(title, None)
        self.assertEqual(reset["source"], "inferred")
        self.assertEqual(removal.remove(c, 1)["effects"]["named_trips"], 0)
        self.assertEqual(c.execute("SELECT count(*) FROM trip_names").fetchone()[0], 2)

    def test_names_on_stays_and_trip_pages(self):
        add_night(self.c)
        self.edit(self.first, "Plum weekend")
        self.assertEqual(lodging.evidence(self.c)["nights"][0]["trip"], "Plum weekend")
        page = history.read(self.c, {"trip": ["5"]})
        self.assertEqual(page["trip_name"]["source"], "owner")
        self.assertEqual(page["lodging"]["nights"][0]["trip"], "Plum weekend")

    def test_changed_membership_detaches_and_rejoining_uses_original_name(self):
        c = self.c
        title = self.edit(self.first, "Plum weekend")
        with c:
            c.execute("DELETE FROM trip_visits WHERE visit_id=1")
        changed = history.read(c, {})
        self.assertEqual(changed["trips"][0]["title"], "Tea trail")
        self.assertEqual(changed["detached_trip_names"][0]["name"], "Plum weekend")
        with self.assertRaises(trip_names.StaleTrip):
            self.edit(title, "Overwritten")
        with c:
            c.execute("DELETE FROM trip_visits")
            c.execute("UPDATE trips SET id=9,name=NULL")
            c.execute("INSERT INTO trip_visits VALUES (9,2),(9,1)")
        current = trip_names.titles(c)[9]
        self.assertEqual((current["key"], current["name"]), (title["key"], title["name"]))
        with self.assertRaises(trip_names.StaleTrip):
            self.edit(title | {"trip_id": None}, None)
        self.assertEqual(self.edit(current, None)["source"], "unknown")

    def test_detached_name_can_be_cleared_without_changing_other_titles(self):
        title = self.edit(self.first, "Plum weekend")
        with self.c:
            self.c.execute("UPDATE trip_visits SET visit_id=3 WHERE visit_id=2")
        other = self.edit(trip_names.titles(self.c)[5], "New group")
        detached = title | {"trip_id": None}
        with self.assertRaises(trip_names.StaleTrip):
            self.edit(detached, "new name")
        self.assertTrue(self.edit(detached, None)["cleared"])
        self.assertEqual(history.read(self.c, {})["detached_trip_names"], [])
        self.assertEqual(trip_names.titles(self.c)[5], other)
        with self.assertRaises(trip_names.StaleTrip):
            self.edit(detached, None)

    def test_invalid_names_and_wrong_archive_cannot_write(self):
        for name in ["", "   ", "a\nb", "a\u200bb", "a" * 161, 123]:
            with self.assertRaises(ValueError):
                self.edit(self.first, name)
        c = fixture()
        self.addCleanup(c.close)
        add_trip(c)
        with self.assertRaises(trip_names.StaleTrip):
            self.edit(trip_names.titles(c)[5], "Wrong store")
        self.assertFalse(self.c.execute("SELECT 1 FROM trip_names").fetchone())
