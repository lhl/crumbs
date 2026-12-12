"""API access-control checks using an empty synthetic evidence store."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from crumbs import api
from asgi_server import LiveServer
from synth import finish_photos


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.server = None

    def tearDown(self):
        if self.server:
            self.server.close()
        self.temp.cleanup()

    def start_server(self, host="127.0.0.1"):
        def run(app, **settings):
            self.server = LiveServer(app, **settings)

        with patch.dict(os.environ, {"CRUMBS_API_TOKEN": "synthetic-test-token"}), \
                patch.object(api.config, "DB_PATH", self.root / "synthetic.db"), \
                patch.object(api.uvicorn, "run", side_effect=run):
            api.serve(host=host, port=0)
        return self.server.url

    def test_non_loopback_requires_nonblank_token_before_connect(self):
        for host in ("0.0.0.0", "", "192.0.2.1", "demo-host"):
            for token in ("", "   "):
                with self.subTest(host=host, token=token), \
                        patch.dict(os.environ, {"CRUMBS_API_TOKEN": token}), \
                        patch.object(api.db, "connect") as connect:
                    with self.assertRaisesRegex(ValueError, "CRUMBS_API_TOKEN is required"):
                        api.serve(host=host, port=0)
                    connect.assert_not_called()

    def test_loopback_defaults_remain_available(self):
        for host in ("127.0.0.1", "localhost"):
            with self.subTest(host=host), patch.dict(os.environ, {"CRUMBS_API_TOKEN": ""}), \
                    patch.object(api.db, "connect"), patch.object(api.uvicorn, "run") as server:
                api.serve(host=host, port=0)
                server.assert_called_once()
                settings = server.call_args.kwargs
                self.assertEqual((settings["host"], settings["port"]), (host, 0))
                self.assertFalse(settings["access_log"])
                self.assertFalse(settings["proxy_headers"])

    def test_bearer_auth_cannot_be_disabled_by_later_environment_change(self):
        base = self.start_server()
        with patch.dict(os.environ, {"CRUMBS_API_TOKEN": ""}):
            for token in (None, "wrong-synthetic-token"):
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                req = urllib.request.Request(base + "/v1/search", headers=headers)
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(req, timeout=3)
                self.assertEqual(err.exception.code, 401)
            req = urllib.request.Request(base + "/v1/search", headers={
                "Authorization": "Bearer synthetic-test-token"})
            with urllib.request.urlopen(req, timeout=3) as response:
                self.assertEqual(json.load(response), {"results": []})
        with urllib.request.urlopen(base + "/v1/health", timeout=3) as response:
            self.assertEqual(json.load(response)["status"], "ok")

    def test_browser_preflight_does_not_authorize_the_following_request(self):
        base = self.start_server()
        req = urllib.request.Request(base + "/v1/ask", method="OPTIONS", headers={
            "Origin": "http://synthetic-ui.invalid", "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization"})
        with urllib.request.urlopen(req, timeout=3) as response:
            self.assertEqual(response.status, 204)
            self.assertIn("Authorization", response.headers["Access-Control-Allow-Headers"])
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/v1/ask?q=synthetic", timeout=3)
        self.assertEqual(err.exception.code, 401)

    def test_real_wildcard_bind_rejects_unauthenticated_requests(self):
        base = self.start_server(host="0.0.0.0")
        self.assertEqual(self.server.server_address[0], "0.0.0.0")
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/v1/search", timeout=3)
        self.assertEqual(err.exception.code, 401)
        req = urllib.request.Request(base + "/v1/search", headers={
            "Authorization": "Bearer synthetic-test-token"})
        with urllib.request.urlopen(req, timeout=3) as response:
            self.assertEqual(json.load(response), {"results": []})

    def test_map_refreshes_after_edits_with_unchanged_ids(self):
        from crumbs import export_spike
        from test_ask_review import build_store

        c = api.db.connect(self.root / "synthetic.db")
        self.addCleanup(c.close)
        api.db.init_schema(c)
        build_store(c)
        with c:
            c.execute("UPDATE media_items SET gps_lat=1, gps_lon=2 WHERE id=1")
        base = self.start_server()

        def fetch():
            req = urllib.request.Request(base + "/v1/map", headers={"Authorization": "Bearer synthetic-test-token"})
            with urllib.request.urlopen(req, timeout=3) as r:
                self.assertEqual(r.headers["Cache-Control"], "no-store")
                return json.load(r)["features"][0]

        with patch.object(export_spike, "export_geojson", wraps=export_spike.export_geojson) as export:
            self.assertEqual(fetch()["geometry"]["coordinates"], [2, 1])
            self.assertEqual(fetch()["properties"]["visit_id"], 1)
            self.assertEqual(export.call_count, 1)
            with c:
                c.execute("UPDATE visit_media SET visit_id=2 WHERE media_id=1")
            self.assertEqual(fetch()["properties"]["visit_id"], 2)
            with c:
                c.execute("UPDATE media_items SET gps_lat=3 WHERE id=1")
            self.assertEqual(fetch()["geometry"]["coordinates"], [2, 3])
            self.assertEqual(export.call_count, 3)
            with c:
                c.execute("""UPDATE media_items SET captured_local='2024-02-29 00:00:00',
                             captured_precision='day',captured_offset_min=NULL WHERE id=1""")
            props = fetch()["properties"]
            self.assertEqual((props["captured_at"], props["precision"], props["captured_utc"]),
                             ("2024-02-29", "day", None))

    def test_owner_can_rename_and_reset_a_trip_without_stale_writes_or_map_cache(self):
        from test_ask_review import build_store
        from test_history import add_trip

        c = api.db.connect(self.root / "synthetic.db")
        api.db.init_schema(c)
        build_store(c)
        add_trip(c)
        c.close()
        base = self.start_server()
        auth = {"Authorization": "Bearer synthetic-test-token", "Content-Type": "application/json"}

        def request(path, body=None):
            data = json.dumps(body).encode() if body else None
            req = urllib.request.Request(base + path, headers=auth, data=data)
            with urllib.request.urlopen(req, timeout=3) as response:
                return json.load(response)

        before = request("/v1/history?trip=5")["trip_name"]
        self.assertEqual(request("/v1/map")["trips"][0]["name_key"], before["key"])
        body = {"trip_id": 5, "key": before["key"], "revision": 0, "name": "  Tea & 湯  "}
        saved = request("/v1/trip-name", body)
        self.assertEqual((saved["name"], saved["source"], saved["suggested"]), ("Tea & 湯", "owner", "Tea trail"))
        self.assertEqual(request("/v1/map")["trips"][0]["name"], saved["name"])
        for extra, code in (({}, 409), ({"name": ""}, 400), ({"name": "x" * 161}, 400),
                            ({"revision": False}, 400), ({"secret": "omit"}, 400)):
            with self.assertRaises(urllib.error.HTTPError) as err:
                request("/v1/trip-name", body | extra)
            self.assertEqual(err.exception.code, code)
        reset = request("/v1/trip-name", body | {"revision": saved["revision"], "name": None})
        self.assertEqual((reset["name"], reset["source"]), ("Tea trail", "inferred"))
        self.assertEqual(request("/v1/map")["trips"][0]["name"], reset["name"])

    def test_review_submission_cannot_be_replayed(self):
        from test_ask_review import build_store

        c = api.db.connect(self.root / "synthetic.db")
        api.db.init_schema(c)
        build_store(c)
        c.close()
        base = self.start_server()
        auth = {"Authorization": "Bearer synthetic-test-token", "Content-Type": "application/json"}
        def inbox(path="/inbox"):
            with urllib.request.urlopen(urllib.request.Request(base + "/v1/review" + path, headers=auth), timeout=3) as r:
                return json.load(r)
        self.assertEqual(inbox()["counts"], {"open": 2})
        self.assertEqual(inbox()["open_by_kind"], {"place": 1, "unknown-food": 1})
        self.assertEqual(inbox("/inbox?kind=unknown-food")["question"]["question_id"], 11)
        self.assertEqual(inbox("?kind=place&limit=1")["questions"][0]["question_id"], 10)
        self.assertEqual(inbox("?kind=sign")["questions"], [])
        with self.assertRaises(urllib.error.HTTPError) as bad_kind:
            inbox("/inbox?kind=invalid")
        self.assertEqual(bad_kind.exception.code, 400)
        req = urllib.request.Request(base + "/v1/review/10", headers=auth, data=b'{"answer":"confirm"}')
        with urllib.request.urlopen(req, timeout=3) as response:
            self.assertEqual(json.load(response)["visit"]["place"]["status"], "confirmed")
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=3)
        self.assertIn("already answered", json.load(err.exception)["error"])
        self.assertEqual(inbox()["counts"], {"open": 1, "answered": 1})
        self.assertEqual(inbox()["history"][0]["name"], "Synthetic Grill")
        filtered = inbox("/inbox?kind=place")
        self.assertIsNone(filtered["question"])
        self.assertEqual(filtered["counts"]["open"], 1)
        self.assertEqual(filtered["open_by_kind"], {"unknown-food": 1})
        self.assertEqual(filtered["calibration"]["positives"], 1)
        self.assertEqual(filtered["calibration"]["needed"], 29)
        reopen = urllib.request.Request(base + "/v1/review/reopen", headers=auth,
                                        data=json.dumps(filtered["history"][0]["reopen"]).encode())
        with urllib.request.urlopen(reopen, timeout=3) as r:
            new_id = json.load(r)["question_id"]
        self.assertGreater(new_id, 11)
        self.assertEqual(inbox()["question"]["question_id"], new_id)
        with self.assertRaises(urllib.error.HTTPError) as stale:
            urllib.request.urlopen(reopen, timeout=3)
        self.assertEqual(stale.exception.code, 409)

    def test_review_and_preview_routes_on_empty_store(self):
        base = self.start_server()
        auth = {"Authorization": "Bearer synthetic-test-token", "Content-Type": "application/json"}
        req = urllib.request.Request(base + "/v1/review/999", method="POST", headers=auth,
                                     data=json.dumps({"answer": "confirm"}).encode())
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=3)
        self.assertEqual(err.exception.code, 400)
        self.assertIn("no such question", json.load(err.exception)["error"])
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(urllib.request.Request(base + "/v1/media/999/preview", headers=auth), timeout=3)
        self.assertEqual(err.exception.code, 404)
        with urllib.request.urlopen(urllib.request.Request(base + "/v1/review", headers=auth), timeout=3) as r:
            self.assertEqual(json.load(r), {"questions": []})

    def test_agent_token_is_read_only_and_capped_at_tier_1(self):
        import sqlite3
        from crumbs import db

        conn = sqlite3.connect(self.root / "synthetic.db", check_same_thread=False)
        conn.row_factory = sqlite3.Row
        db.init_schema(conn)
        conn.execute("INSERT INTO source_imports (kind,scope,source_ref) VALUES ('photos','synthetic','synthetic')")
        conn.execute("INSERT INTO media_items (id,content_hash,source_path,rel_path,captured_at,gps_lat,gps_lon,import_id) "
                     "VALUES (1,'h1','synthetic','synthetic/a.jpg','2025-01-01 12:00:00',35.011634,135.768134,1)")
        conn.execute("INSERT INTO classifications (media_id,model,checkpoint,labels_json) VALUES "
                     "(1,'muse-glimmer-30b','synthetic','{\"category\": \"food\"}')")
        finish_photos(conn, 540)
        conn.commit()
        env = {"CRUMBS_API_TOKEN": "synthetic-owner", "CRUMBS_AGENT_TOKEN": "synthetic-agent"}
        with patch.dict(os.environ, env):
            server = LiveServer(api.create_app(conn))
        base = server.url

        def get(path, tok):
            req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {tok}"})
            with urllib.request.urlopen(req, timeout=3) as r:
                return json.load(r)
        try:
            owner = get("/v1/search?category=food&tier=2", "synthetic-owner")["results"][0]
            agent = get("/v1/search?category=food&tier=2", "synthetic-agent")["results"][0]
            self.assertEqual((owner["lat"], owner["rel_path"]), (35.011634, "synthetic/a.jpg"))
            self.assertEqual(agent["lat"], 35.01)  # rounded: tier capped at 1
            self.assertNotIn("rel_path", agent)
            with patch("crumbs.agent.run_agent", return_value={
                    "status": "answered", "answer": "synthetic", "results": [{"visit_id": i, "review": {}} for i in range(15)],
                    "agent": {"used": True, "latency_s": 1.0, "error": None,
                              "trace": [{"step": "tool", "tool": "search_dishes"}, {"step": "answer"}]}}) as run:
                a = get("/v1/ask?q=synthetic&agent=1&near=current", "synthetic-agent")
                o = get("/v1/ask?q=synthetic&agent=1", "synthetic-owner")
                self.assertEqual([call.kwargs["owner"] for call in run.call_args_list], [False, True])
            self.assertEqual((len(a["results"]), a["agent"]), (10, {"used": True, "latency_s": 1.0, "error": None, "lookups": 1}))
            self.assertEqual(a["current_location"], {"as_of": None, "age_s": None})  # phone never posted
            self.assertEqual((len(o["results"]), len(o["agent"]["trace"])), (15, 2))
            self.assertNotIn("review", a["results"][0])
            self.assertIn("review", o["results"][0])
            self.assertEqual(get("/v1/history", "synthetic-owner")["places"], [])
            self.assertEqual(get("/v1/checkins", "synthetic-owner")["items"], [])
            self.assertIn("items", get("/v1/photos", "synthetic-owner"))
            self.assertEqual(get("/v1/documents", "synthetic-owner")["items"], [])
            for path in ("/v1/documents", "/v1/photos", "/v1/checkins", "/v1/plans/tripit/1/checkins",
                         "/v1/photos?scope=related&q=tea", "/v1/photos?scope=recurring",
                         "/v1/checkins?view=stops", "/v1/ask?q=check-in+stops+with+GPS+support&agent=1",
                         "/v1/events", "/v1/review/inbox",
                         "/v1/history", "/v1/history?visit=1", "/v1/map", "/v1/media/1/similar",
                         "/v1/lodging", "/v1/labels/1", "/v1/labels/sample", "/v1/cues",
                         "/v1/ask?q=my+stays", "/v1/ask?q=where+did+I+stay&agent=1",
                         "/v1/ask?q=hotel+bookings&agent=1", "/v1/ask?q=my+planned+stays",
                         "/v1/ask?q=my+flights", "/v1/ask?q=flight+to+JFK&agent=1",
                         "/v1/ask?q=my+trips", "/v1/ask?q=trip+timeline&agent=1",
                         "/v1/ask?q=my+shortlist", "/v1/ask?q=places+I+liked&agent=1",
                         "/v1/ask?q=recurring+dishes", "/v1/ask?q=which+dishes+appear+most+often&agent=1",
                         "/v1/ask?q=my+check-ins", "/v1/ask?q=when+did+I+check+in&agent=1"):
                with self.assertRaises(urllib.error.HTTPError) as err:
                    get(path, "synthetic-agent")
                self.assertEqual(err.exception.code, 403)
            for path, code in (("/v1/checkins?year=x", 400), ("/v1/checkins?venue_at=1", 404),
                               ("/v1/photos?scope=invalid", 400), ("/v1/photos?q=a&q=b", 400),
                               ("/v1/photos?scope=related&q=tea", 409), ("/v1/photos?scope=related", 400),
                               ("/v1/photos?scope=related&q=tea&grouped=1", 400),
                               ("/v1/photos?scope=related&q=tea&offset=24", 400),
                               ("/v1/photos?scope=recurring&grouped=1", 400),
                               ("/v1/photos?scope=recurring&dish=invalid", 400),
                               ("/v1/photos?scope=recurring&dish=" + "a"*64, 404),
                               ("/v1/documents?offset=-1", 400), ("/v1/documents?offset=1&offset=2", 400),
                               ("/v1/documents?total=1", 400),
                               ("/v1/photos?grouped=1&grouped=0", 400), ("/v1/photos?grouped=2", 400),
                               ("/v1/history?visit=1", 404), ("/v1/history?offset=x", 400),
                               ("/v1/media/1/similar", 404), ("/v1/media/1/similar?limit=-1", 400)):
                with self.assertRaises(urllib.error.HTTPError) as err:
                    get(path, "synthetic-owner")
                self.assertEqual(err.exception.code, code)
            for path in ("/v1/review/1", "/v1/review/reopen", "/v1/review/request", "/v1/current", "/v1/labels/1",
                         "/v1/cues/1",
                         "/v1/lodging", "/v1/trip-name"):
                req = urllib.request.Request(base + path, method="POST", data=b'{"lat": 1, "lon": 2}',
                                             headers={"Authorization": "Bearer synthetic-agent"})
                with self.subTest(path=path):
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        urllib.request.urlopen(req, timeout=3)
                    self.assertEqual(err.exception.code, 403)
        finally:
            server.close()
            conn.close()

    def test_agent_docs_are_served_without_auth(self):
        base = self.start_server()
        with urllib.request.urlopen(base + "/v1/openapi.json", timeout=3) as r:
            self.assertIn("/v1/ask", json.load(r)["paths"])
        with urllib.request.urlopen(base + "/v1/skill", timeout=3) as r:
            self.assertIn("Always check health first", r.read().decode())

    def test_tokenless_writes_refuse_foreign_origins(self):
        import sqlite3
        from crumbs import db

        conn = sqlite3.connect(self.root / "synthetic.db", check_same_thread=False)
        conn.row_factory = sqlite3.Row
        db.init_schema(conn)
        with patch.dict(os.environ, {"CRUMBS_API_TOKEN": ""}):
            server = LiveServer(api.create_app(conn))
        base = server.url
        try:
            for origin, code in (("http://synthetic-site.invalid", 403), ("http://127.0.0.1:5173", 400)):
                req = urllib.request.Request(base + "/v1/review/1", method="POST", data=b'{"answer": "confirm"}',
                                             headers={"Origin": origin, "Content-Type": "application/json"})
                with self.subTest(origin=origin):
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        urllib.request.urlopen(req, timeout=3)
                    self.assertEqual(err.exception.code, code)
        finally:
            server.close()
            conn.close()

    def test_cli_rejects_unauthenticated_lan_bind(self):
        env = dict(os.environ, CRUMBS_DB=str(self.root / "cli.db"), CRUMBS_API_TOKEN="")
        result = subprocess.run([sys.executable, "-m", "crumbs.cli", "serve", "--host", "0.0.0.0", "--port", "0"],
                                env=env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertIn("CRUMBS_API_TOKEN is required", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse((self.root / "cli.db").exists())


class PrivacyTierTests(unittest.TestCase):
    """Exercise authenticated requests through the actual HTTP handlers."""

    def setUp(self):
        from test_netguard import _conn, _Server

        root = self.enterContext(tempfile.TemporaryDirectory())
        c = _conn(Path(root) / "fixture.db")
        self.addCleanup(c.close)
        with c:
            c.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES ('photos','fixture','fixture')")
            c.execute("INSERT INTO media_items(content_hash,source_path,rel_path,import_id) "
                      "VALUES ('synthetic','fixture','private-file.jpg',1)")
            c.execute("INSERT INTO places(external_id,name,kind,lat,lon,source) "
                      "VALUES ('external-example','Fixture','cafe',35.011634,135.768134,'fixture')")
            c.execute("INSERT INTO visits(started_at,ended_at,center_lat,center_lon,created_by) "
                      "VALUES ('2025-01-01 20:00:00','2025-01-01 21:00:00',35.011634,135.768134,'fixture')")
            c.execute("INSERT INTO visits(center_lat,center_lon,created_by) VALUES (35,135,'fixture')")
        with patch.dict(os.environ, CRUMBS_API_TOKEN="owner", CRUMBS_AGENT_TOKEN="agent"):
            self.srv = _Server(api.create_app(c))
        self.addCleanup(self.srv.close)

    def get(self, path, token="agent", status=200):
        r, body = self.srv.request("GET", path, {"Authorization": "Bearer " + token})
        self.assertEqual(r.status, status, (path, body))
        return json.loads(body)

    def test_public_health_is_inert_and_archive_status_is_owner_only(self):
        with patch.object(api, "glimmer_status", return_value={"state": "ready"}) as probe, patch.dict(
                os.environ, CRUMBS_GENERAL_BASE_URL="https://private.invalid", CRUMBS_GENERAL_MODEL="/private/path",
                CRUMBS_ALLOW_REMOTE_MODELS="1", CRUMBS_GENERAL_API_KEY_ENV="OMIT"):
            response, body = self.srv.request("GET", "/v1/health")
            self.assertEqual((response.status, json.loads(body)), (200, {"status": "ok"}))
            self.assertEqual(self.get("/v1/health"), {"status": "ok"})
            self.get("/v1/status", status=403)
            self.get("/v1/status", "wrong", 401)
            self.get("/v1/status?tier=0", "owner", 403)
            self.get("/v1/storage", status=403)
            self.get("/v1/storage", "wrong", 401)
            self.get("/v1/storage?tier=0", "owner", 403)
            storage = self.get("/v1/storage", "owner")
            self.assertEqual(storage["analysis_referenced"], 1)
            self.assertGreater(storage["database_bytes"], 0)
            self.assertNotIn("/", json.dumps(storage))
            report = self.get("/v1/status", "owner")
            self.assertEqual(report["counts"]["media_items"], 1)
            self.assertEqual(report["sources"][0]["records"], 1)
            self.assertEqual(report["remote_roles"], ["general"])
            self.assertEqual(report["models"]["general"], "custom")
            for private in ("private", "fixture", "OMIT"):
                self.assertNotIn(private, json.dumps(report))
            probe.assert_not_called()
            self.assertEqual(self.get("/v1/health", "owner")["remote_roles"], ["general"])
            probe.assert_called_once()

    def test_place_sector_filter_applies_before_tier_redaction(self):
        for path in ("/v1/places?q=Fixture", "/v1/nearby?lat=35.01&lon=135.77"):
            self.assertEqual(self.get(path + "&sector=food")["places"][0]["sector"], "food")
            self.assertEqual(self.get(path + "&sector=transport&tier=0"), {"count": 0})
            self.assertEqual(self.get(path + "&sector=shop", "owner")["places"], [])
            self.get(path + "&sector=unsupported", status=400)

    def test_places_and_named_anchors_obey_role_and_tier(self):
        for path, key in (("/v1/places?q=Fixture", "places"), ("/v1/nearby?lat=35.01&lon=135.77", "places"),
                          ("/v1/anchor?name=Fixture", "anchor")):
            with self.subTest(path=path):
                for token, tier in (("agent", 2), ("owner", 1), ("owner", 2)):
                    item = self.get(f"{path}&tier={tier}", token)[key]
                    item = item[0] if isinstance(item, list) else item
                    if token == "owner" and tier == 2:
                        self.assertEqual(item["lat"], 35.011634)
                    else:
                        self.assertEqual((item["lat"], item["lon"]), (35.01, 135.77))
                        self.assertNotIn("external_id", item)
                only_count = self.get(path + "&tier=0")
                self.assertEqual(only_count, {"visit_count" if key == "anchor" else "count": 1})
        self.assertEqual(self.get("/v1/visits?to=2025-01-01&tier=0"), {"count": 1})

    def test_rounded_search_membership_matches_displayed_points(self):
        for route in ("anchor", "nearby"):
            path = f"/v1/{route}?lat=35.01&lon=135.77&radius_m=10"
            count = "visit_count" if route == "anchor" else "count"
            self.assertEqual(self.get(path + "&tier=0"), {count: 1})
            restricted = self.get(path + "&tier=2")
            precise = self.get(path + "&tier=2", "owner")
            if route == "nearby":
                self.assertEqual(restricted["places"][0]["distance_m"], 0)
                self.assertFalse(precise["places"])
            else:
                self.assertEqual(restricted["visits"][0]["distance_to_anchor_m"], 0)
                self.assertFalse(precise["visits"])
        path = "/v1/ask?q=when+was+I+near+me&lat=35.0201&lon=135.768134&tier=2"
        self.assertEqual(self.get(path)["status"], "unknown")
        self.assertEqual(self.get(path, "owner")["status"], "answered")
        with patch("crumbs.agent.run_agent", return_value={
                "status": "unknown", "answer": "unknown", "results": []}) as action:
            self.get(path + "&agent=1")
            self.assertTrue(action.call_args.kwargs["approximate"])

    def test_no_details_or_path_matches_when_redacted(self):
        for route in ("/v1/review", "/v1/ask", "/v1/visit/1", "/v1/media/1/preview", "/v1/map"):
            self.get(route + "?tier=0", "owner", 403)
        self.get("/v1/review", "agent", 403)
        self.assertEqual(self.get("/v1/search?q=private-file&tier=2"), {"results": []})
        self.assertEqual(len(self.get("/v1/search?q=private-file&tier=2", "owner")["results"]), 1)

    def test_bad_parameters_and_failures_never_echo_sensitive_input(self):
        for path in ("search?tier=", "visits?tier=0&tier=1", "search?limit=-1", "ask?lat=1",
                     "nearby?lat=nan&lon=12", "anchor?radius_m=0", "anchor?lat=private"):
            self.assertEqual(self.get("/v1/" + path, status=400), {"error": "invalid request parameters"})
        with patch.object(api.queries, "search_name", side_effect=RuntimeError("private")):
            self.assertEqual(self.get("/v1/places", status=500), {"error": "request failed"})
        with patch("sys.stderr") as log:
            self.srv.request("GET", "/v1/private", {"Authorization": "private"})
            self.assertNotIn("private", str(log.write.call_args_list))


if __name__ == "__main__":
    unittest.main()
