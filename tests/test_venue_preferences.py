"""Venue choices are explicit, reversible, private and independent of rankings."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from crumbs import checkins, db, foursquare, migrations, pipeline, venue_preferences as choices
from crumbs.sources import removal
from test_foursquare import checkin


def record(uid, venue="omit-first", days=0, name="Synthetic Tea"):
    data = checkin(uid, name)
    data["venue"]["id"] = venue
    data["createdAt"] += days * 86400
    return data


class PreferenceTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.c = self.enterContext(closing(db.connect(self.root / "test.db")))
        with patch.object(migrations, "MIGRATIONS", [m for m in migrations.MIGRATIONS if m[0] < 57]):
            db.init_schema(self.c)
            self.put(record(1))
        db.init_schema(self.c)
        self.assertEqual(self.page()["total"], 1)

    def put(self, *items):
        return foursquare.import_bytes(self.c, json.dumps(items).encode())

    def page(self, **params):
        page = checkins.owner_timeline(self.c, {k: [v] for k, v in params.items()})
        self.assertNotIn("omit-", str(page))
        return page

    def mark(self, item, saved=False, liked=False, conn=None):
        return choices.change(conn or self.c, item["id"], item["preference"]["key"], saved, liked)

    def test_exact_venue_across_dates_without_inference(self):
        self.put(record(2, days=1, name="Renamed Tea"), record(3, venue="omit-other"), record(4, None))
        pipeline.run(self.c, inference=False)
        page = self.page()
        self.assertNotIn("preference", next(row for row in page["items"] if row["at_venue"] is None))
        self.assertEqual(self.page(preference="liked")["items"], [])
        repeated, = self.page(view="returns")["items"]
        self.assertFalse(repeated["preference"]["saved"])
        self.mark(repeated, saved=True)
        same = self.page(preference="saved", view="venues")
        self.assertEqual((same["total"], same["matching_checkins"]), (1, 2))
        first, = self.page(preference="saved", q="Synthetic Tea")["items"]
        self.assertFalse(first["preference"]["liked"])
        self.assertEqual(self.page(preference="liked")["total"], 0)
        self.mark(first, saved=True, liked=True)
        self.assertEqual(self.page(preference="liked", year="2025", photos="no-photos")["total"], 2)
        self.assertEqual(self.page(preference="liked", year="2024")["total"], 0)
        db.init_schema(self.c)
        current, = self.page(view="returns")["items"]
        self.mark(current, liked=True)
        self.assertEqual(self.page(preference="saved")["total"], 0)
        self.assertEqual(self.page(preference="liked")["total"], 2)
        self.assertEqual(pipeline.run(self.c, inference=False), {})
        self.assertNotIn("preference", str(checkins.timeline(self.c, {})))
        self.assertNotIn("preference", str(checkins.answer(self.c, "My check-ins by venue")))

    def test_stale_form_after_clear_or_reassignment_and_database_copy(self):
        row, = self.page()["items"]
        with closing(db.connect(self.root / "copy.db")) as copy:
            self.c.backup(copy)
            with self.assertRaises(choices.StalePreference):
                self.mark(row, saved=True, conn=copy)
        self.mark(row, liked=True)
        with self.assertRaises(choices.StalePreference):
            self.mark(row, saved=True)
        self.mark(self.page()["items"][0])
        with self.assertRaises(choices.StalePreference):
            self.mark(row, saved=True)
        self.mark(self.page()["items"][0], saved=True)
        stale = self.page()["items"][0]
        self.put(record(1, venue="omit-new"))
        self.assertEqual(self.page(preference="saved")["total"], 0)
        self.assertEqual(self.page()["inactive"], 1)
        inactive, = self.page(preference="inactive")["items"]
        with self.assertRaises(choices.StalePreference):
            self.mark(stale)
        with self.assertRaises(choices.StalePreference):
            self.mark(inactive, liked=True)
        self.put(record(2))
        self.assertEqual(self.page(preference="saved")["total"], 1)
        with self.assertRaises(choices.StalePreference):
            self.mark(inactive)
        self.put(record(2, venue="omit-new"))
        self.mark(self.page(preference="inactive")["items"][0])
        self.assertEqual(self.page()["inactive"], 0)
        self.assertEqual(self.page(preference="inactive")["items"], [])

    def test_withdrawal_cannot_restore_old_preferences(self):
        c = self.c
        code = removal.remove(c, 1)["confirmation"]
        self.mark(self.page()["items"][0], saved=True)
        self.assertIn("saved or liked", str(removal.remove(c, 1)["blocked"]))
        self.put(record(2))
        self.mark(self.page()["items"][0])
        with self.assertRaisesRegex(ValueError, "Confirmation"):
            removal.remove(c, 1, code)
        removal.remove(c, 2, removal.remove(c, 2)["confirmation"])
        self.assertEqual(self.page(preference="saved")["total"], 0)
        self.mark(self.page()["items"][0], liked=True)
        self.mark(self.page()["items"][0])
        removal.remove(c, 1, removal.remove(c, 1)["confirmation"])
        self.put(record(1))
        self.assertEqual(self.page(preference="liked")["total"], 0)
        self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())

    def test_unknown_filters_and_inactive_paging(self):
        for query in ({"preference": "maybe"}, {"preference": "inactive", "q": "tea"},
                      {"preference": "inactive", "offset": "-1"}):
            with self.assertRaises(ValueError):
                self.page(**query)
        self.put(record(2, venue="omit-other"))
        for item in self.page()["items"]:
            self.mark(item, saved=True)
        self.put(record(1, None), record(2, None))
        with patch.object(checkins, "PAGE_SIZE", 1):
            first = self.page(preference="inactive")
            second = self.page(preference="inactive", offset="1")
            self.assertEqual((first["next"], second["previous"], second["next"]), (1, 0, None))
            self.assertNotEqual(first["items"][0]["id"], second["items"][0]["id"])
