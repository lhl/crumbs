"""Time handling: schema migration of an old store, capture-time parsing,
the current_media_time view, offset estimation, and grouping on UTC
(AUDIT BUG-05, BUG-07, BUG-08, BUG-09, BUG-10; REF-01, REF-02).
Synthetic data only; places are public city centers."""
from datetime import datetime
import sqlite3
import unittest

from crumbs import capture, db, migrations, runs, tz
from crumbs.group import group_all
from crumbs.timeutil import utc_ms

DELHI, KATHMANDU, NYC, TOKYO, OSAKA = (28.61, 77.21), (27.70, 85.32), (40.71, -74.0), (35.68, 139.76), (34.69, 135.50)


def _new():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    c.execute("INSERT INTO source_imports (id,kind,scope,source_ref) VALUES (1,'photos','synthetic','synthetic')")
    return c


def _photo(c, mid, local, pos=None, offset=None, camera: str | None = "Phone", gps_utc=None, precision="second"):
    lat, lon = pos or (None, None)
    c.execute(
        "INSERT INTO media_items (id,content_hash,source_path,rel_path,captured_at,captured_at_source,captured_local,"
        "captured_offset_min,captured_precision,gps_utc,gps_lat,gps_lon,camera_model,import_id) "
        "VALUES (?,?,'synthetic','synthetic.jpg',?,'exif',?,?,?,?,?,?,?,1)",
        (mid, f"h{mid}", local, local, offset, precision, gps_utc, lat, lon, camera))


def _times(c):
    return {r["media_id"]: dict(r) for r in c.execute("SELECT * FROM current_media_time")}


class MigrationTests(unittest.TestCase):
    def test_baseline_store_upgrades_without_losing_source_values(self):
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.executescript(db.SCHEMA)  # a store as it stood at the hackathon submission
        c.execute("INSERT INTO source_imports (id,kind,scope,source_ref) VALUES (1,'photos','s','s')")
        for mid, ts in ((1, "2025-01-01 12:00:00"), (2, "2024-08-19 08:41:30+09:00"), (3, ""), (4, None),
                        (5, "2024-04-31 11:11:00+01:00")):
            c.execute("INSERT INTO media_items (id,content_hash,source_path,rel_path,captured_at,captured_at_source,import_id) "
                      "VALUES (?,?,'s','s.jpg',?,?,1)", (mid, f"h{mid}", ts, "exif" if ts is not None else "none"))
        c.execute("INSERT INTO tz_estimates (media_id,offset_hours,track_distance_m,created_by) VALUES (1,9,12.5,'tz-v1(track-match,hourly)')")
        c.execute("UPDATE media_items SET gps_lat = 0, gps_lon = 0 WHERE id = 4")  # a camera with no fix
        c.commit()

        db.init_schema(c)
        rows = {r["id"]: r for r in c.execute("SELECT * FROM media_items")}
        self.assertEqual(rows[1]["captured_local"], "2025-01-01 12:00:00")
        self.assertIsNone(rows[1]["captured_offset_min"])
        self.assertEqual((rows[2]["captured_local"], rows[2]["captured_offset_min"]), ("2024-08-19 08:41:30", 540))
        self.assertEqual(rows[2]["captured_at"], "2024-08-19 08:41:30+09:00")  # source value untouched
        self.assertEqual((rows[3]["captured_local"], rows[3]["captured_at_source"]), (None, "none"))
        self.assertEqual((rows[4]["gps_lat"], rows[4]["gps_null_island"]), (None, 1))
        self.assertEqual(rows[5]["captured_at"], "2024-04-31 11:11:00+01:00")
        self.assertIsNone(rows[5]["captured_local"])
        self.assertIsNone(rows[5]["captured_offset_min"])
        old = c.execute("SELECT offset_min, method, created_by FROM tz_estimates").fetchone()
        self.assertEqual(tuple(old), (540, "track", "tz-v1(track-match,hourly)"))
        self.assertEqual(migrations.version(c), migrations.MIGRATIONS[-1][0])
        self.assertEqual(migrations.migrate(c), [])  # idempotent

    def test_fresh_and_upgraded_stores_have_the_same_schema(self):
        fresh = _new()
        old = sqlite3.connect(":memory:")
        old.executescript(db.SCHEMA)
        db.init_schema(old)

        def shape(conn):
            return sorted(tuple(r) for r in conn.execute(
                "SELECT m.name, p.name, p.type FROM sqlite_master m, pragma_table_info(m.name) p WHERE m.type='table'"))
        self.assertEqual(shape(fresh), shape(old))


class CaptureTests(unittest.TestCase):
    def test_valid_clock_and_matching_offset_only(self):
        row = {"DateTimeOriginal": "2023:02:29 11:34:56", "CreateDate": "2024:02:29 13:01:00",
               "OffsetTimeOriginal": "+08:00", "OffsetTimeDigitized": "+05:45", "OffsetTime": "-02:00"}
        t = capture.capture_fields("img.jpg", row)
        self.assertEqual((t["captured_local"], t["captured_offset_min"]), ("2024-02-29 13:01:00", 345))
        row.pop("OffsetTimeDigitized")
        self.assertIsNone(capture.capture_fields("img.jpg", row)["captured_offset_min"])
        row["DateTimeOriginal"] = "2024:02:29 14:00:12.111-0330"
        for bad in ("+00:60", "bad+01:00", "+14:01", "-12:15", "+99:00"):
            row["OffsetTimeOriginal"] = bad
            self.assertEqual(capture.capture_fields("img.jpg", row)["captured_offset_min"], -210)
        row["DateTimeOriginal"] = "2024-02-29T14:00:12.345Z"
        self.assertEqual(capture.capture_fields("img.jpg", row)["captured_offset_min"], 0)
        row["DateTimeOriginal"] = "2024:02:29 25:00:00"
        row.pop("CreateDate")
        self.assertIsNone(capture.capture_fields("img.jpg", row)["captured_local"])
        self.assertEqual(capture.capture_fields("IMG_20241230_111213.jpg", row)["captured_at_source"], "filename")

    def test_gps_time_uses_explicit_offset_and_fractional_seconds(self):
        self.assertEqual(capture.gps_utc({"GPSDateTime": "2025:03:01 12:00:00.000123+05:30"}),
                         "2025-03-01 06:30:00")
        self.assertIsNone(capture.gps_utc({"GPSDateTime": "2025:03:01 12:00:00+25:00"}))

    def test_exif_offset_and_gps_time(self):
        t = capture.capture_fields("2025/03/01/IMG_1.HEIC", {
            "DateTimeOriginal": "2025:03:01 12:00:00", "OffsetTimeOriginal": "+05:30",
            "GPSDateTime": "2025:03:01 06:29:58Z"})
        self.assertEqual((t["captured_local"], t["captured_offset_min"], t["gps_utc"], t["captured_at_source"]),
                         ("2025-03-01 12:00:00", 330, "2025-03-01 06:29:58", "exif"))

    def test_fallbacks(self):
        self.assertEqual(capture.capture_fields("x/PXL_20250213_123456789.jpg", {})["captured_local"], "2025-02-13 12:34:56")
        self.assertEqual(capture.capture_fields("Screenshot 2025-02-13 at 12.34.56.png", {})["captured_at_source"], "filename")
        day = capture.capture_fields("2025/05/13/IMG_1075_QVo1ZnF.JPG", {})
        self.assertEqual((day["captured_at_source"], day["captured_precision"], day["captured_local"]),
                         ("path-date", "day", "2025-05-13 00:00:00"))
        self.assertEqual(capture.capture_fields("misc/IMG_1075.JPG", {})["captured_at_source"], "none")
        self.assertIsNone(capture.from_filename("IMG_20251399_999999.jpg"))  # not a date


class TimeViewTests(unittest.TestCase):
    def test_recorded_offset_wins_and_day_dates_have_no_instant(self):
        c = _new()
        _photo(c, 1, "2025-03-01 12:00:00", offset=330)
        _photo(c, 2, "2025-03-01 12:00:00")
        _photo(c, 3, "2025-03-01 00:00:00", precision="day")
        for mid in (1, 2):
            c.execute("INSERT INTO tz_estimates (media_id,offset_min,method,created_by) VALUES (?,-300,'gps-zone',?)", (mid, tz.ALGO))
        t = _times(c)
        self.assertEqual((t[1]["utc"], t[1]["tz_source"]), ("2025-03-01 06:30:00", "exif-offset"))
        self.assertEqual((t[2]["utc"], t[2]["tz_source"]), ("2025-03-01 17:00:00", "gps-zone"))
        self.assertIsNone(t[3]["utc"])


class EstimateTests(unittest.TestCase):
    def test_anonymous_cameras_use_nearby_clocks_but_have_no_default(self):
        c = _new()
        _photo(c, 1, "2025-03-01 13:00:00", camera=None, offset=-240)
        _photo(c, 2, "2025-03-01 16:00:00", camera="Known", offset=345)
        _photo(c, 3, "2025-03-01 16:03:00", camera=None)
        _photo(c, 4, "2025-03-08 12:00:00", camera=None)
        _photo(c, 5, "2025-03-08 12:00:00", camera="  ")
        tz.estimate(c)
        t = _times(c)
        self.assertEqual((t[3]["offset_min"], t[3]["tz_source"]), (345, "propagated-other"))
        self.assertIsNone(t[4]["utc"])
        self.assertIsNone(t[5]["utc"])

    def test_both_sides_and_only_one_offset_in_window(self):
        c = _new()
        local = datetime(2025, 3, 1, 12)

        def insert(key, stamp, offset):
            c.execute("""INSERT INTO checkin_observations(provider,external_id,checked_utc,offset_min,import_id)
                         VALUES ('foursquare',?,?,?,1)""", (key, stamp, offset))

        insert("start", "2025-02-28 18:15:00", 345)
        insert("equal", "2025-03-01 06:15:00", 345)
        insert("after", "2025-03-01 18:15:01", 345)
        insert("missing", "2025-03-01 13:00:00", None)
        self.assertIsNone(tz.CheckinClocks(c).bracket(local))
        insert("after", "2025-03-01 18:15:00", 345)
        self.assertEqual(tz.CheckinClocks(c).bracket(local), 345)
        insert("other", "2025-03-01 05:00:00", 330)
        self.assertIsNone(tz.CheckinClocks(c).bracket(local))
        c.execute("UPDATE checkin_observations SET historical=1 WHERE external_id='other'")
        self.assertEqual(tz.CheckinClocks(c).bracket(local), 345)

    def test_bracket_refresh_and_withdrawal_keep_stronger_evidence(self):
        from test_checkins import add
        from crumbs import pipeline

        c = _new()
        _photo(c, 1, "2025-03-01 13:00:00", camera=None)
        _photo(c, 2, "2025-03-01 13:00:00", camera=None, precision="day")
        _photo(c, 3, "2025-03-10 13:00:00", camera=None, offset=330)
        _photo(c, 4, "2025-03-10 14:00:00", camera=None)
        add(c, "start", when="2025-03-01 03:00:00")
        add(c, "other1", when="2025-03-10 03:00:00")
        add(c, "other2", when="2025-03-10 07:00:00")
        pipeline.run(c, inference=False)
        self.assertIsNone(_times(c)[1]["utc"])
        add(c, "end", when="2025-03-01 05:00:00")
        self.assertIn("group", pipeline.run(c, inference=False))
        t = _times(c)
        self.assertEqual((t[1]["utc"], t[1]["tz_source"]), ("2025-03-01 04:00:00", "checkin-bracket"))
        self.assertIsNone(t[2]["utc"])
        self.assertEqual(t[3]["tz_source"], "exif-offset")
        self.assertEqual((t[4]["offset_min"], t[4]["tz_source"]), (330, "propagated-other"))
        add(c, "far", when="2020-04-02 01:00:00")
        self.assertEqual(list(pipeline.run(c, inference=False)), ["tz", "place-links", "reconcile"])
        with c:
            c.execute("DELETE FROM checkin_observations WHERE external_id='end'")
        self.assertIn("group", pipeline.run(c, inference=False))
        self.assertIsNone(_times(c)[1]["utc"])
        self.assertFalse(c.execute("SELECT 1 FROM visit_media WHERE media_id=1").fetchone())

    def test_off_grid_fix_falls_back_to_zone_without_changing_recorded_offset(self):
        local = "2025-03-01 12:00:00"
        clock = datetime.fromisoformat(local)
        self.assertEqual(tz.gps_time_offset(clock, "2025-03-01 06:25:00"), 330)
        self.assertEqual(tz.gps_time_offset(clock, "2025-03-01 12:00:00+05:45"), 345)
        self.assertIsNone(tz.gps_time_offset(clock, "2025-03-01 06:24:59"))
        self.assertIsNone(tz.gps_time_offset(clock, "2025-03-01 06:22:30"))
        self.assertIsNone(tz.gps_time_offset(clock, "2025-03-01 06:35:01"))
        c = _new()
        _photo(c, 1, local, TOKYO, gps_utc="2025-03-01 02:51:00")
        _photo(c, 2, local, TOKYO, offset=330, gps_utc="2025-03-01 02:51:00")
        tz.estimate(c)
        t = _times(c)
        self.assertEqual((t[1]["offset_min"], t[1]["tz_source"]), (540, "gps-zone"))
        self.assertEqual((t[2]["offset_min"], t[2]["tz_source"]), (330, "exif-offset"))

    def test_stale_gps_time_needs_a_closer_fit_to_override_the_local_zone(self):
        c = _new()
        local = "2025-03-01 12:00:00"
        # A local clock at noon and an old fix can resemble a different offset.
        _photo(c, 1, local, TOKYO, gps_utc="2025-03-01 02:45:31")
        _photo(c, 2, local, TOKYO, gps_utc="2025-03-01 02:45:30")
        _photo(c, 3, local, TOKYO, gps_utc="2025-03-01 02:44:29")
        _photo(c, 4, local, TOKYO, gps_utc="2025-03-01 02:55:00")
        _photo(c, 5, local, gps_utc="2025-03-01 02:46:01")
        _photo(c, 6, local, TOKYO, offset=0, gps_utc="2025-03-01 02:46:01")
        tz.estimate(c)
        times = _times(c)
        self.assertEqual([(times[mid]["offset_min"], times[mid]["tz_source"]) for mid in range(1, 7)], [
            (540, "gps-zone"), (555, "gps-time"), (540, "gps-zone"), (540, "gps-time"),
            (555, "gps-time"), (0, "exif-offset")])
        self.assertEqual(c.execute("SELECT gps_utc FROM media_items WHERE id=1").fetchone()[0], "2025-03-01 02:45:31")
        self.assertIsNone(tz.gps_time_offset(datetime.fromisoformat(local), "2025-03-01 11:44:29", zone_offset=0))

    def test_methods(self):
        c = _new()
        _photo(c, 1, "2025-03-01 12:00:00", DELHI)
        _photo(c, 2, "2025-03-01 12:00:00", KATHMANDU)
        _photo(c, 3, "2025-07-01 12:00:00", NYC)
        _photo(c, 4, "2025-01-15 12:00:00", NYC)
        _photo(c, 5, "2025-03-01 21:00:00", TOKYO, gps_utc="2025-03-01 12:00:03")
        _photo(c, 6, "2025-03-01 14:00:00", camera="Phone")  # no GPS, 2 h after photo 1/2
        _photo(c, 7, "2025-01-01 09:00:00", camera="OldCam", offset=60)
        _photo(c, 8, "2025-01-05 09:00:00", camera="OldCam")  # no anchor within 24 h
        _photo(c, 9, "2025-03-01 12:00:00", TOKYO, gps_utc="2025-02-27 01:13:00")  # stale fix: ignored
        _photo(c, 10, "2025-07-01 13:00:00", camera="Glasses")  # no GPS, no offset; phone photo 1 h earlier
        out = tz.estimate(c)
        got = {r["media_id"]: (r["offset_min"], r["method"]) for r in c.execute("SELECT * FROM tz_estimates")}
        self.assertEqual(got[1], (330, "gps-zone"))
        self.assertEqual(got[2], (345, "gps-zone"))
        self.assertEqual(got[3], (-240, "gps-zone"))  # daylight time
        self.assertEqual(got[4], (-300, "gps-zone"))
        self.assertEqual(got[5], (540, "gps-time"))
        self.assertEqual(got[6][1], "propagated")
        self.assertEqual(got[8], (60, "camera-default"))
        self.assertEqual(got[9], (540, "gps-zone"))
        self.assertEqual(got[10], (-240, "propagated-other"))
        self.assertNotIn(7, got)  # recorded offset: nothing to estimate
        self.assertEqual(out["observed_offset"], 1)

    def test_track_overrides_a_camera_day_whose_clock_was_on_utc(self):
        c = _new()
        c.execute("INSERT INTO source_imports (id,kind,scope,source_ref) VALUES (2,'wanderings','s','s')")
        track = [("2025-04-30 17:00:00", OSAKA), ("2025-04-30 18:50:00", OSAKA),
                 ("2025-05-01 02:30:00", TOKYO), ("2025-05-01 04:00:00", TOKYO)]
        for ts, (lat, lon) in track:
            ms = utc_ms(ts)
            c.execute("INSERT INTO location_records (source,recorded_at,ts_ms,lat,lon,accuracy_m,import_id) "
                      "VALUES ('wanderings',?,?,?,?,10,2)", (ts, ms, lat, lon))
        for mid, hm in ((1, "03:00"), (2, "03:20"), (3, "03:40")):
            _photo(c, mid, f"2025-05-01 {hm}:00", TOKYO, camera="Cam2")
        out = tz.estimate(c)
        got = {r["media_id"]: (r["offset_min"], r["method"]) for r in c.execute("SELECT * FROM tz_estimates")}
        self.assertEqual(got, {1: (0, "track"), 2: (0, "track"), 3: (0, "track")})
        self.assertEqual(out["track_overrides"], 3)


class GroupOnUtcTests(unittest.TestCase):
    def test_flight_east_to_west_orders_by_instant_not_wall_clock(self):
        c = _new()
        _photo(c, 1, "2025-06-01 17:00:00", TOKYO, offset=540)        # 08:00 UTC
        _photo(c, 2, "2025-06-01 06:00:00", (21.30, -157.85), offset=-600)  # 16:00 UTC, earlier wall clock
        _photo(c, 3, "2025-06-02 00:00:00", precision="day")
        out = group_all(c)
        rows = c.execute("SELECT v.started_utc, vm.media_id FROM visits v JOIN visit_media vm ON vm.visit_id = v.id "
                         "ORDER BY v.started_utc").fetchall()
        self.assertEqual([r["media_id"] for r in rows], [1, 2])
        self.assertEqual(rows[0]["started_utc"], "2025-06-01 08:00:00")
        self.assertEqual(out["untimed_photos"], 1)
        self.assertEqual(out["trips"], 0)  # no home period in two photos: nothing to be away from

    def test_stale_versions_are_replaced_and_runs_recorded(self):
        c = _new()
        _photo(c, 1, "2025-06-01 12:00:00", TOKYO, offset=540)
        c.execute("INSERT INTO visits (id,started_at,ended_at,photo_count,created_by) VALUES (99,'x','x',0,'group-v0(old)')")
        group_all(c)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM visits WHERE created_by='group-v0(old)'").fetchone()[0], 0)
        run = c.execute("SELECT stage, status, stats_json FROM runs").fetchone()
        self.assertEqual((run["stage"], run["status"]), ("group", "ok"))
        self.assertIn('"visits": 1', run["stats_json"])

        with self.assertRaises(RuntimeError):
            with runs.run(c, "demo-stage", "demo-v1"):
                raise RuntimeError("synthetic failure")
        failed = c.execute("SELECT status, error FROM runs WHERE stage='demo-stage'").fetchone()
        self.assertEqual(tuple(failed), ("failed", "RuntimeError: synthetic failure"))


if __name__ == "__main__":
    unittest.main()
