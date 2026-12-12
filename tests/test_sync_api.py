"""Exercise the actual guarded API with a controlled owner history endpoint."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import tempfile
import threading
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from asgi_server import live_api
from crumbs import api, db, foursquare, pipeline
from test_foursquare import checkin


class SyncTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = root / "store.db"
        with closing(db.connect(self.store)) as c:
            db.init_schema(c)
        self.enterContext(patch.dict(os.environ, {"CRUMBS_API_TOKEN": "owner", "CRUMBS_AGENT_TOKEN": "agent"}))
        self.token = self.enterContext(patch.object(foursquare, "access_token", return_value="omit-token"))
        self.fetch = self.enterContext(patch.object(foursquare, "page"))
        self.base = self.enterContext(live_api(api.create_app(db.ThreadLocalConnection(self.store))))

    def request(self, data=None, *, role="owner", status=200, path="/v1/sync/foursquare"):
        request = Request(self.base + path, json.dumps(data).encode() if data is not None else None,
                          {"Authorization": "Bearer " + role, "Content-Type": "application/json"})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as err:
            response = err
        with response:
            self.assertEqual(response.status, status)
            payload = response.read()
            self.assertNotIn(b"omit", payload)
            return json.loads(payload)

    def test_requires_owner_and_explicit_scope(self):
        self.assertEqual(self.request(), {"state": "idle"})
        self.request(role="agent", status=403)
        self.request({"scope": "checkins"}, role="agent", status=403)
        self.request({"scope": "checkins"}, role="wrong", status=401)
        for body in ({}, {"scope": "photos"}, {"scope": "checkins", "token": "omit"}):
            self.request(body, status=400)
        self.token.assert_not_called()
        self.fetch.assert_not_called()

    def test_import_removal_checks_the_exact_preview_and_rolls_back_on_failure(self):
        path = "/v1/imports/1/removal"
        self.request(role="agent", path=path, status=403)
        self.request(path=path + "?tier=0", status=403)
        self.request(path=path, status=404)
        with closing(db.connect(self.store)) as c:
            foursquare.import_bytes(c, json.dumps([checkin("omit-first", "omit-name")]).encode())
        report = self.request(path=path)
        self.assertEqual(report["batch"]["retained"], {"checkin_versions": 1})
        self.assertFalse(report["blocked"])
        self.assertEqual(report, self.request(path=path))
        edit = {"action": "remove", "confirmation": report["confirmation"]}
        self.request(edit, role="agent", path=path, status=403)
        self.request(edit, path=path + "?tier=0", status=403)
        for bad in ({}, {"action": "remove"}, edit | {"action": "preview"}, edit | {"extra": "omit"},
                    edit | {"confirmation": None}, edit | {"confirmation": "omit"}):
            self.request(bad, path=path, status=400)
        self.request(edit | {"confirmation": "0" * 20}, path=path, status=409)
        with closing(db.connect(self.store)) as c:
            foursquare.import_bytes(c, json.dumps([checkin("omit-second", "omit-next")]).encode())
        self.request(edit, path=path, status=409)
        edit["confirmation"] = self.request(path=path)["confirmation"]
        self.request(edit, path="/v1/imports/2/removal", status=409)
        with patch.object(pipeline, "run", side_effect=RuntimeError("omit-stage")):
            self.request(edit, path=path, status=503)
        self.assertEqual(self.request(path=path)["confirmation"], edit["confirmation"])
        result = self.request(edit, path=path)
        self.assertEqual(result["removed"], 1)
        self.assertIn("reconcile", result["rebuilt"])
        self.request(edit, path=path, status=404)
        self.request(path=path, status=404)
        self.assertEqual([i["id"] for i in self.request(path="/v1/imports")["items"]], [2])
        with closing(db.connect(self.store)) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM checkins").fetchone()[0], 1)
            self.assertFalse(pipeline.stale_stages(c))
        self.fetch.assert_not_called()
        self.token.assert_not_called()

    def test_saved_preference_prevents_removal_until_cleared(self):
        path = "/v1/imports/1/removal"
        with closing(db.connect(self.store)) as c:
            foursquare.import_bytes(c, json.dumps([checkin("omit-first")]).encode())
        edit = {"action": "remove", "confirmation": self.request(path=path)["confirmation"]}
        def save(saved):
            row, = self.request(path="/v1/checkins")["items"]
            self.request(row["preference"] | {"saved": saved}, path="/v1/checkins/1/preference")
        save(True)
        blocked = self.request(path=path)
        self.assertNotIn("confirmation", blocked)
        self.assertIn("saved or liked", str(blocked["blocked"]))
        self.request(edit, path=path, status=409)
        save(False)
        self.request(edit, path=path, status=409)
        edit["confirmation"] = self.request(path=path)["confirmation"]
        self.assertEqual(self.request(edit, path=path)["removed"], 1)

    def test_venue_choices_require_owner_and_current_evidence(self):
        with closing(db.connect(self.store)) as c:
            foursquare.import_bytes(c, json.dumps([checkin("omit-a"), checkin("omit-b")]).encode())
        listing = "/v1/checkins"
        path = listing + "/2/preference"
        self.request(path=listing + "?preference=liked", role="agent", status=403)
        self.request(path=listing + "?preference=inactive", role="agent", status=403)
        item, = self.request(path=listing + "?view=venues")["items"]
        edit = item["preference"] | {"saved": True}
        self.request(edit, role="agent", path=path, status=403)
        self.request(edit, path=path + "?tier=0", status=403)
        self.request(edit, path=listing + "/1/preference", status=409)
        for bad in ({"key": edit["key"]}, edit | {"saved": 1}, edit | {"liked": "yes"}, edit | {"extra": "omit"}):
            self.request(bad, path=path, status=400)
        self.assertEqual(self.request(edit, path=path), {"saved": True, "liked": False})
        self.request(edit, path=path, status=409)
        self.assertEqual(self.request(path=listing + "?preference=saved")["total"], 2)
        self.assertEqual(self.request(path=listing + "?preference=liked")["total"], 0)
        self.request(path=listing + "?preference=hidden", status=400)
        self.token.assert_not_called()
        self.fetch.assert_not_called()

    def test_photo_offsets_require_owner_and_a_current_single_photo(self):
        from test_time import _photo

        with closing(db.connect(self.store)) as c:
            c.execute("INSERT INTO source_imports(id,kind,scope,source_ref) VALUES (1,'photos','test','omit')")
            _photo(c, 1, "2025-06-03 00:05:00", camera=None)
            _photo(c, 2, "2025-06-03 00:06:00", camera=None)
            c.commit()
        path = "/v1/media/1/offset"
        self.request(role="agent", status=403, path=path)
        self.request(status=404, path="/v1/media/3/offset")
        form = self.request(path=path)
        self.assertTrue(form["editable"])
        self.assertNotIn("content_hash", form)
        answer = {"key": form["key"], "offset_min": 345}
        self.request(answer, path=path, role="agent", status=403)
        self.request(answer, path=path + "?tier=0", status=403)
        self.request(answer, path="/v1/media/2/offset", status=409)
        for bad in ({"key": form["key"]}, answer | {"offset_min": 901}, answer | {"offset_min": True},
                    answer | {"offset_min": "0"}, answer | {"extra": "omit"}):
            self.request(bad, path=path, status=400)
        result = self.request(answer, path=path)
        self.assertIn("group", result["completed"])
        self.assertEqual(result["clock"]["utc"], "2025-06-02 18:20:00")
        self.assertEqual(self.request(path=path)["source"], "owner")
        self.request(answer, path=path, status=409)
        selected, = self.request(path="/v1/photos?scope=adjusted")["items"]
        self.assertTrue(selected["saved_offset"])
        restored = self.request({"key": result["clock"]["key"], "offset_min": None}, path=path)
        self.assertIsNone(restored["clock"]["utc"])
        self.assertEqual(self.request(path="/v1/photos?scope=adjusted")["total"], 0)
        self.fetch.assert_not_called()

    def test_planned_stay_answers_are_private_versioned_and_clearable_after_cancel(self):
        from test_plan_reviews import booking

        with closing(db.connect(self.store)) as c:
            booking(c)
        path = "/v1/lodging/plans"
        plan, = self.request(path="/v1/lodging")["scheduled"]
        answer = plan["review"] | {"decision": "stay"}
        self.request(answer, path=path, role="agent", status=403)
        self.request(answer, path=path + "?tier=0", status=403)
        self.request(answer | {"revision": False}, path=path, status=400)
        self.request(answer | {"name": "omit-change"}, path=path, status=400)
        saved = self.request(answer, path=path)
        self.assertEqual(saved["decision"], "stay")
        self.request(answer, path=path, status=409)
        with closing(db.connect(self.store)) as c:
            booking(c, revision=1, cancelled=True)
        self.request(saved | {"decision": "dismiss"}, path=path, status=409)
        old, = self.request(path="/v1/lodging")["detached_plans"]
        self.assertEqual(old["review"], saved)
        cleared = self.request(saved | {"decision": "clear"}, path=path)
        self.assertIsNone(cleared["decision"])
        self.assertFalse(self.request(path="/v1/lodging")["detached_plans"])

    def test_home_periods_never_return_points_and_edits_reserve_the_rebuild_slot(self):
        from test_group import HOME

        path = "/v1/home-periods"
        self.request(path=path, role="agent", status=403)
        self.request(path=path + "?tier=0", status=403)
        with closing(db.connect(self.store)) as c:
            with c:
                c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES ('photos','omit','omit')")
                c.executemany("""INSERT INTO media_items(content_hash,source_path,rel_path,captured_local,
                    captured_offset_min,captured_precision,gps_lat,gps_lon,import_id)
                    VALUES (?,'omit','omit',?,540,'second',?,?,1)""",
                    [(f"synthetic-{i}", f"2025-01-{i:02d} 23:00:00", *HOME) for i in range(1, 14)])
            pipeline.run(c, inference=False)
        period, = self.request(path=path)["items"]
        self.assertEqual(set(period), {"key", "revision", "started_on", "ended_on", "nights",
                                      "active", "decision", "area"})
        body = {"key": period["key"], "revision": 0, "decision": "exclude"}
        self.request(body, path=path, role="agent", status=403)
        self.request(body | {"token": "omit"}, path=path, status=400)
        self.request(body | {"decision": "omit"}, path=path, status=400)
        entered, proceed = threading.Event(), threading.Event()

        def pause(*args, **kwargs):
            entered.set()
            self.assertTrue(proceed.wait(4))
            raise RuntimeError("omit")

        with patch.object(pipeline, "refresh_trips", side_effect=pause), ThreadPoolExecutor(1) as workers:
            post = workers.submit(self.request, body, path=path, status=503)
            try:
                self.assertTrue(entered.wait(3))
                self.request(body, path=path, status=409)
                self.request({"scope": "derived"}, path="/v1/rebuild", status=409)
                self.request({"scope": "checkins"}, status=409)
            finally:
                proceed.set()
            self.assertIn("Could not update", post.result()["error"])
        self.assertEqual(self.request(path=path)["items"], [period])
        self.assertEqual(self.request(body, path=path)["active"], 0)
        self.request(body, path=path, status=409)
        self.fetch.assert_not_called()

    def test_trip_boundaries_require_current_owner_review(self):
        from test_group import Store
        from test_trip_boundaries import archive

        path = "/v1/trip-boundaries"
        self.request(role="agent", path=path, status=403)
        self.request(role="wrong", path=path, status=401)
        self.request(path=path + "?tier=0", status=403)
        self.request(path=path, status=409)
        for invalid in ("trip=1", "trip=", "other=omit", "trip=" + "a"*64 + "&trip=" + "a"*64):
            self.request(path=path + "?" + invalid, status=400)
        seed = Store()
        self.addCleanup(seed.c.close)
        archive(seed)
        with closing(db.connect(self.store)) as c:
            seed.c.backup(c)
        title = self.request(path="/v1/history?trip=1")["trip_name"]
        view = path + "?trip=" + title["key"]
        data = self.request(path=view)
        self.assertEqual([r["action"] for r in data["items"]], ["split", "split", "join"])
        option = data["items"][0]
        self.assertEqual(option["gap_seconds"], 24 * 3600 - 300)
        self.assertEqual(option["before"]["near"], "Taipei")
        for text in ("source_path", "gps_lat", "center_lat", "media_ids_json"):
            self.assertNotIn(text, json.dumps(data))
        body = {"key": option["key"], "state": data["state"], "decision": "split"}
        self.request(body, path=path, role="agent", status=403)
        self.request(body | {"extra": "omit"}, path=path, status=400)
        self.request(body | {"decision": "omit"}, path=path, status=400)
        self.request(body | {"decision": "join"}, path=path, status=409)
        self.request(body | {"state": "0"*64}, path=path, status=409)
        before = self.request(path="/v1/map")
        self.assertEqual(self.request(body, path=path)["trips"], 3)
        changed = self.request(path="/v1/map")
        self.assertEqual(len(changed["trips"]), len(before["trips"]) + 1)
        self.assertEqual(self.request(path="/v1/history?trip=1")["boundary_source"], "owner")
        self.request(path=view, status=409)
        self.request(body, path=path, status=409)
        edits = self.request(path=path)
        self.assertEqual(edits["items"][0]["decision"], "split")
        undo = body | {"decision": "clear", "state": edits["state"]}
        with patch.object(pipeline, "refresh_trips", side_effect=RuntimeError("omit")):
            self.request(undo, path=path, status=503)
        self.assertEqual(self.request(path=path), edits)
        self.assertEqual(self.request(undo, path=path)["trips"], 2)
        self.assertEqual(self.request(path=path)["items"], [])
        self.fetch.assert_not_called()

    def test_stop_boundaries_are_owner_only_and_reject_replayed_edits(self):
        from test_group import Store
        from test_stop_boundaries import sample

        path = "/v1/stop-boundaries"
        self.request(role="agent", path=path, status=403)
        self.request(role="wrong", path=path, status=401)
        self.request(path=path + "?tier=0", status=403)
        self.request(path=path, status=409)
        for invalid in ("visit=0", "visit=", "other=omit", "visit=1&visit=1"):
            self.request(path=path + "?" + invalid, status=400)
        seed = Store()
        self.addCleanup(seed.c.close)
        sample(seed)
        with closing(db.connect(self.store)) as c:
            seed.c.backup(c)
        self.request(path=path + "?visit=999", status=409)
        current = self.request(path="/v1/history?visit=1")["stops"][0]
        page = self.request(path=path + "?visit=1")
        self.assertEqual(page["stop_key"], current["stop_key"])
        self.assertEqual([i["action"] for i in page["items"]], ["split", "split", "join"])
        body = {"key": page["items"][0]["key"], "state": page["state"], "decision": "split"}
        self.request(body, path=path, role="agent", status=403)
        self.request(body | {"extra": "omit"}, path=path, status=400)
        self.request(body | {"decision": "omit"}, path=path, status=400)
        self.request(body | {"state": "c"*64}, path=path, status=409)
        with patch.object(pipeline, "refresh_stop_edit", side_effect=RuntimeError("omit")):
            self.request(body, path=path, status=503)
        self.assertEqual(self.request(path=path + "?visit=1"), page)
        result = self.request(body, path=path)
        self.assertEqual(result["stops"], 4)
        self.request(body, path=path, status=409)
        saved = self.request(path=path)
        self.assertEqual(saved["items"][0]["decision"], "split")
        new = self.request(path=f"/v1/history?visit={result['after']}")["stops"][0]
        self.assertEqual(new["boundary_source"], "owner")
        self.assertNotEqual(new["stop_key"], current["stop_key"])
        clear = body | {"decision": "clear", "state": saved["state"]}
        self.assertEqual(self.request(clear, path=path)["stops"], 3)
        self.assertEqual(self.request(path=path)["items"], [])
        self.fetch.assert_not_called()

    def test_import_ledger_filters_and_paginates_without_source_details(self):
        path = "/v1/imports"
        self.request(role="agent", path=path, status=403)
        self.request(role="wrong", path=path, status=401)
        for invalid in ("source=omit", "before=0", "before=9223372036854775808"):
            self.request(path=path + "?" + invalid, status=400)
        self.fetch.return_value = ([checkin("omit-checkin", "omit-venue")], 1)
        self.request({"scope": "checkins"})
        self.fetch.return_value = ([checkin("omit-checkin", "omit-new")], 1)
        self.request({"scope": "checkins"})
        with closing(db.connect(self.store)) as c, c:
            c.executemany("INSERT INTO source_imports(kind,scope,source_ref) VALUES (?,'omit','omit')",
                          [("photos",)] * 18 + [("omit-unknown",)])
        first = self.request(path=path)
        self.assertEqual(len(first["items"]), 20)
        self.assertEqual(first["items"][0]["source"], "other")
        self.assertEqual(first["items"][-1]["events"], 1)
        self.assertEqual(first["next_before"], 2)
        last = self.request(path=path + "?before=2")
        self.assertIsNone(last["next_before"])
        older, = last["items"]
        self.assertEqual((older["retained"], older["events"]), ({"checkin_versions": 1}, 0))
        batches = self.request(path=path + "?source=foursquare")["items"]
        self.assertEqual(batches, [first["items"][-1], older])

    def test_progress_duplicate_failure_retry_and_replay(self):
        body = {"scope": "checkins"}
        entered = threading.Event()
        proceed = threading.Event()

        def pause(token, offset):
            self.assertEqual(token, "omit-token")
            if offset == 0:
                return [checkin("omit-2", "omit-venue")], 2
            entered.set()
            self.assertTrue(proceed.wait(4))
            raise ValueError("omit-provider-detail")

        self.fetch.side_effect = pause
        with ThreadPoolExecutor(1) as workers:
            post = workers.submit(self.request, body, status=502)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.request(), {"state": "running", "read": 1, "reported": 2})
                self.request(body, status=409)
                self.request({"scope": "derived"}, path="/v1/rebuild", status=409)
                path = "/v1/imports/1/removal"
                code = self.request(path=path)["confirmation"]
                busy = self.request({"action": "remove", "confirmation": code}, path=path, status=409)
                self.assertIn("already running", busy["error"])
                busy = self.request({"key": "0" * 64, "state": "0" * 64, "decision": "split"},
                                    path="/v1/trip-boundaries", status=409)
                self.assertIn("already running", busy["error"])
                busy = self.request({"key": "0" * 64, "state": "0" * 64, "decision": "split"},
                                    path="/v1/stop-boundaries", status=409)
                self.assertIn("already running", busy["error"])
            finally:
                proceed.set()
            self.assertIn("interrupted", post.result()["error"])
        self.assertEqual(self.request()["state"], "failed")
        with closing(db.connect(self.store)) as c:
            self.assertIsNone(foursquare.coverage(c))
            self.assertEqual(c.execute("SELECT count(*) FROM checkins").fetchone()[0], 1)
        self.fetch.side_effect = None
        self.fetch.return_value = ([checkin("omit-2", "omit-venue"), checkin("omit-1")], 2)
        self.assertEqual(self.request(body)["new"], 1)
        self.assertEqual(self.request(body)["new"], 0)
        self.assertEqual(self.request()["state"], "done")
        with closing(db.connect(self.store)) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM checkins").fetchone()[0], 2)
            self.assertEqual([r[0] for r in c.execute("SELECT status FROM runs ORDER BY id")], ["failed", "ok", "ok"])

    def test_rebuild_is_owner_only_and_offline_even_after_a_sync(self):
        body = {"scope": "derived"}
        path = "/v1/rebuild"
        self.assertEqual(self.request(path=path), {"state": "idle"})
        self.request(role="agent", path=path, status=403)
        self.request(body, role="agent", path=path, status=403)
        self.request(body, role="wrong", path=path, status=401)
        for invalid in ({}, {"scope": "photos"}, {**body, "path": "omit"}, {**body, "inference": True}):
            self.request(invalid, path=path, status=400)
        with patch.object(pipeline, "_models", side_effect=AssertionError("not offline")) as model:
            result = self.request(body, path=path)
            self.assertEqual(result["completed"], [s.name for s in pipeline.stages()])
            self.assertEqual(self.request(body, path=path)["completed"], [])
            self.fetch.return_value = ([checkin("omit-1")], 1)
            self.request({"scope": "checkins"})
            self.assertEqual(self.request(body, path=path)["completed"], ["tz", "place-links", "reconcile"])
            self.assertEqual(self.request(path="/v1/status")["stale"], [])
            self.fetch.assert_called_once()
            model.assert_not_called()

    def test_rebuild_progress_blocks_web_writes_and_sanitizes_failure(self):
        body = {"scope": "derived"}
        path = "/v1/rebuild"
        entered, proceed = threading.Event(), threading.Event()

        def pause(*args, **kwargs):
            entered.set()
            self.assertTrue(proceed.wait(4))
            raise ValueError("omit-internal-detail")

        with patch.object(pipeline.group, "build_stops", side_effect=pause), ThreadPoolExecutor(1) as workers:
            post = workers.submit(self.request, body, path=path, status=500)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.request(path=path), {"state": "running", "stage": "group", "completed": ["tz"]})
                self.request(body, path=path, status=409)
                self.request({"scope": "checkins"}, status=409)
            finally:
                proceed.set()
            self.assertIn("interrupted", post.result()["error"])
        self.assertEqual(self.request(path=path)["state"], "failed")
        result = self.request(body, path=path)
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["completed"], [s.name for s in pipeline.stages()][1:])
        self.fetch.assert_not_called()
