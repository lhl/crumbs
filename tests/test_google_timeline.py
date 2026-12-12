"""Fabricated Google Timeline records using public city centers only."""

import json
import sqlite3
from unittest import TestCase

from crumbs import db, events, google_timeline, history
from crumbs.sources import files, ledger, removal


def legacy(**extra):
    return {"placeVisit": {
        "duration": {"startTimestampMs": "1748736000123", "endTimestampMs": "1748739600456"},
        "location": {"placeId": "omit-id", "name": "Ink <paper> studio", "address": "omit-address",
                     "latitudeE7": 350116000, "longitudeE7": 1357681000, "sourceInfo": {"deviceTag": "omit-device"}},
        "childVisits": [{"name": "omit child"}], "otherCandidateLocations": [{"name": "omit nearby"}], **extra}}


def device(**extra):
    return {"startTime": "2025-06-01T00:00:00.123+09:00", "endTime": "2025-06-01T01:00:00+09:00",
            "startTimeTimezoneUtcOffsetMinutes": 540, "endTimeTimezoneUtcOffsetMinutes": 540,
            "visit": {"topCandidate": {"placeId": "omit-id", "probability": 0.77,
                                       "placeLocation": {"latLng": "35.0116000°, 135.7681000°"}}}, **extra}


def example():
    return json.dumps({"timelineObjects": [legacy(), {"activitySegment": {"secret": "omit"}}]}).encode()


class TimelineTests(TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        db.init_schema(self.c)
        self.addCleanup(self.c.close)

    def load(self, raw):
        return google_timeline.import_bytes(self.c, json.dumps(raw).encode("utf-8-sig"))

    def test_takeout_preserves_precision_and_private_place_reference(self):
        c = self.c
        raw = {"timelineObjects": [legacy(), legacy(), {"activitySegment": {"name": "omit"}}]}
        result = self.load(raw)
        self.assertEqual(result, {"format": "semantic", "read": 2, "non_visits": 1, "new": 1,
                                  "without_coordinates": 0})
        row = c.execute("SELECT * FROM timeline_visits").fetchone()
        self.assertEqual((row["lat"], row["lon"]), (35.0116, 135.7681))
        self.assertEqual(row["starts_utc"], "2025-06-01 00:00:00.123000")
        self.assertEqual(row["ends_utc"], "2025-06-01 01:00:00.456000")
        self.assertEqual(len(row["place_key"]), 64)
        self.assertNotIn("omit", " ".join(c.iterdump()))
        self.assertEqual(self.load({"timelineObjects": [legacy()]})["new"], 0)
        self.assertEqual(len(ledger.read(c)["items"]), 1)
        self.assertEqual(events.calendar(c)["days"], [{"key": "2025-06-01", "timeline": 1}])
        page = history.read(c, {"day": ["2025-06-01"]})
        self.assertFalse(page["stops"])
        estimate, = page["events"]["timeline"]
        self.assertEqual(estimate["name"], "Ink <paper> studio")
        self.assertEqual(estimate["provenance"], "provider-estimate")
        self.assertNotIn("35.0116", json.dumps(page))
        self.assertNotIn(row["place_key"], json.dumps(page))
        for table in ("location_records", "checkins", "visits", "home_periods"):
            self.assertEqual(c.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_array_and_device_offsets_do_not_infer_location_points_from_raw_tracks(self):
        sample = {"semanticSegments": [device(), {"timelinePath": [{"name": "omit"}]}],
                  "rawSignals": [{"position": "omit"}], "userLocationProfile": {"home": "omit"}}
        self.assertEqual(self.load(sample)["new"], 1)
        candidate = {"placeID": "omit-id", "placeLocation": "geo:-33.8688,151.2093", "semanticType": "HOME",
                     "name": "omit-private"}
        mobile = [device(visit={"topCandidate": candidate}, startTime="2025-05-31T15:00:00.123Z")]
        self.assertEqual(self.load(mobile)["format"], "array")
        first, second = self.c.execute("SELECT * FROM timeline_visits ORDER BY id")
        self.assertEqual(first["place_key"], second["place_key"])
        self.assertEqual(first["starts_utc"], "2025-05-31 15:00:00.123000")
        self.assertEqual(second["starts_at"], first["starts_at"])
        self.assertEqual((second["lat"], second["lon"]), (-33.8688, 151.2093))
        self.assertNotIn("omit", " ".join(self.c.iterdump()))
        self.assertEqual(len(events.on_day(self.c, "2025-06-01")["timeline"]), 2)
        self.assertFalse(events.on_day(self.c, "2025-05-31")["timeline"])

    def test_older_iso_duration_and_missing_coordinates_stay_unknown(self):
        item = legacy(location={"placeId": "omit-id", "name": "omit-private", "semanticType": "TYPE_WORK"},
                      duration={"startTimestamp": "2025-05-31T23:00:00Z", "endTimestamp": "2025-06-01T01:00:00Z"})
        self.assertEqual(self.load({"timelineObjects": [item]})["without_coordinates"], 1)
        row = self.c.execute("SELECT * FROM timeline_visits").fetchone()
        self.assertEqual((row["lat"], row["lon"], row["name"]), (None, None, None))
        self.assertNotIn("omit", " ".join(self.c.iterdump()))

    def test_reject_uncertain_clocks_broken_points_and_partial_files(self):
        for bad in (device(startTime="2025-06-01T00:00:00"), device(startTimeTimezoneUtcOffsetMinutes=60),
                    device(startTime="2025-06-01T00:00:00+08:60"),
                    device(endTime="2025-05-31T23:00:00+09:00"), device(visit={}),
                    device(visit={"topCandidate": {"placeLocation": "geo:1,200"}}), None):
            with self.assertRaisesRegex(ValueError, "segment 2"):
                self.load({"semanticSegments": [device(), bad]})
        for raw in ({"locations": []}, {"rawSignals": []}, [{"timelinePath": []}],
                    {"timelineObjects": [legacy(location={"latitudeE7": True, "longitudeE7": 22})]},
                    {"timelineObjects": [], "semanticSegments": [device()]}):
            with self.assertRaises(ValueError):
                self.load(raw)
        self.assertFalse(ledger.read(self.c)["items"])

    def test_preview_ledger_withdraw_and_reimport(self):
        raw = example()
        p = files.import_file(self.c, "google-timeline", raw)
        self.assertEqual(p["writes"], 1)
        self.assertFalse(events.calendar(self.c)["days"])
        files.import_file(self.c, "google-timeline", raw, p["confirm"])
        batch, = ledger.read(self.c, "google-timeline")["items"]
        self.assertEqual(batch["events"], 1)
        self.assertEqual(batch["retained"], {"timeline_estimates": 1})
        plan = removal.remove(self.c, batch["id"])
        self.assertEqual(removal.remove(self.c, batch["id"], plan["confirmation"])["rebuilt"], [])
        self.assertFalse(events.calendar(self.c)["days"])
        self.assertEqual(google_timeline.import_bytes(self.c, raw)["new"], 1)
        self.assertFalse(list(self.c.execute("PRAGMA foreign_key_check")))
