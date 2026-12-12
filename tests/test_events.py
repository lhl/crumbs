"""Only synthetic source observations enter the calendar."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from crumbs import events, flighty, history, itinerary
from test_checkins import add, fixture
from test_flighty import flight, write_csv
from test_itinerary import calendar, event


class EventsTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.tmp = Path(self.enterContext(TemporaryDirectory()))

    def test_checkins_before_photo_history_and_current_only(self):
        c = self.c
        add(c, name="Old", when="2012-01-31 20:15:00")
        add(c, name="New", when="2012-01-31 20:15:00")
        add(c, key="omit", name="No offset", when="2012-01-31 20:16:00")
        with c:
            c.execute("UPDATE checkin_observations SET offset_min=NULL WHERE external_id='omit'")
        idx = events.calendar(c)
        self.assertEqual(idx["counts"], {"photos": 3, "foursquare": 2})
        self.assertEqual((idx["dated_days"], idx["without_visits"]), (5, 2))
        out = history.read(c, {"day": ["2012-02-01"]})
        self.assertEqual(out["total"], 0)
        check, = out["events"]["checkins"]
        self.assertEqual((check["time"], check["name"]), ("2012-02-01 05:15:00", "New"))
        fallback = events.on_day(c, "2012-01-31")
        self.assertIsNone(fallback["checkins"][0]["offset_min"])
        self.assertNotIn("omit", json.dumps(fallback))
        with self.assertRaises(LookupError):
            history.read(c, {"day": ["2012-02-02"]})
        for invalid in ("2012-02-30", "20120201", "2012-01", "2012-W04-3"):
            with self.assertRaises(ValueError):
                events.on_day(c, invalid)

    def test_precision_ungrouped_and_unknown_photo_dates(self):
        c = self.c
        with c:
            c.execute("""INSERT INTO media_items(content_hash,source_path,rel_path,captured_local,captured_precision,
                captured_at_source,import_id) VALUES
                ('untimed','omit','omit',NULL,NULL,'none',1),
                ('day','omit','omit','2012-02-03 00:00:00','day','path-date',1)""")
        day = events.on_day(c, "2012-02-03")
        self.assertNotIn("omit", json.dumps(day))
        photo, = day["photos"]
        self.assertEqual(photo["captured_local"], "2012-02-03")
        self.assertEqual((photo["utc"], photo["visit_id"], photo["precision"]), (None, None, "day"))
        self.assertEqual(events.calendar(c)["undated"], {"photos": 1})
        photo, = events.on_day(c, "2025-11-24")["photos"]
        self.assertEqual((photo["visit_id"], photo["utc"], photo["tz_source"]), (1, "2025-11-24 03:10:00", "exif-offset"))
        c.execute("UPDATE media_items SET captured_local='2025-11-25 00:10:00' WHERE id=1")
        first, second = events.on_day(c, "2025-11-25")["photos"]
        self.assertEqual((first["visit_id"], first["visit_day"]), (1, "2025-11-24"))
        self.assertEqual(second["visit_day"], "2025-11-25")

    def test_gps_summary_without_positions(self):
        c = self.c
        with c:
            c.execute("""INSERT INTO location_records(source,recorded_at,ts_ms,lat,lon,import_id) VALUES
                ('wanderings','2012-01-01 10:00:00',1,12,34,1), ('wanderings','2012-01-01 11:00:00',2,12,34,1),
                ('owner-device','2012-01-01 11:00:00',2,12,34,1)""")
        out = events.on_day(c, "2012-01-01")
        self.assertEqual(len(out["tracks"]), 2)
        track = next(t for t in out["tracks"] if t["source"] == "wanderings")
        self.assertEqual(track, {"source": "wanderings", "count": 2, "first_utc": "2012-01-01 10:00:00",
                                 "last_utc": "2012-01-01 11:00:00"})
        self.assertEqual(events.calendar(c)["days"][0], {"key": "2012-01-01", "gps": 3})

    def test_current_plans_do_not_imply_presence_or_include_cancelled_events(self):
        c = self.c
        file = self.tmp / "omit.csv"
        write_csv(file, flight())
        flighty.import_flighty(c, file)
        file = self.tmp / "omit.ics"
        file.write_text(calendar(event("one", "Check-in: Planned House"), event("two", "Excluded")))
        itinerary.import_tripit(c, file)
        file.write_text(calendar(event("one", "Check-in: Later House", sequence=1),
                                 event("two", "Excluded", sequence=1, extra="STATUS:CANCELLED\n")))
        itinerary.import_tripit(c, file)
        day = history.read(c, {"day": ["2025-06-01"]})
        self.assertEqual(day["stops"], [])
        records = day["events"]["travel"]
        self.assertEqual(len(records), 2)
        self.assertEqual({r["provider"] for r in records}, {"tripit", "flighty"})
        self.assertIn("Later House", json.dumps(records))
        for private in ("omit", "Excluded", "Planned House"):
            self.assertNotIn(private, json.dumps(day))
        file = self.tmp / "omit.csv"
        write_csv(file, flight(Canceled="true"))
        flighty.import_flighty(c, file)
        self.assertEqual([r["provider"] for r in events.on_day(c, "2025-06-01")["travel"]], ["tripit"])
