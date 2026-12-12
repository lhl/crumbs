"""Exercise the real ASGI boundary on synthetic stores."""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import tempfile
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import patch

from asgi_server import LiveServer
from crumbs import api, db
from test_ask_review import build_store
from test_foursquare import checkin


class BoundaryTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "api.db"
        conn = db.connect(path)
        db.init_schema(conn)
        build_store(conn)
        with conn:
            conn.execute("""INSERT INTO stays(started_at,ended_at,center_lat,center_lon,point_count,created_by)
                            VALUES ('2025-11-24 03:00:00','2025-11-24 04:00:00',35,135,8,'fixture')""")
            conn.execute("INSERT INTO visit_stays VALUES (1,1,42.35,'overlap')")
        conn.close()
        with patch.dict(os.environ, CRUMBS_API_TOKEN="owner", CRUMBS_AGENT_TOKEN="agent"):
            app = api.create_app(db.ThreadLocalConnection(path))
        self.live = LiveServer(app)
        self.addCleanup(self.live.close)

    def request(self, path, token="owner", data=None, extra=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.live.server_port, timeout=4)
        try:
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            headers.update(extra or {})
            conn.request("GET" if data is None else "POST", path, body=data, headers=headers)
            r = conn.getresponse()
            self.assertEqual(r.getheader("Cache-Control"), "no-store")
            return r.status, json.loads(r.read())
        finally:
            conn.close()

    def test_owner_writes_checked_before_parsing_and_limit_applies_to_chunks(self):
        oversized = [b'{"value":"', b"omit" * 16384, b'"}']
        for data in (oversized, b"".join(oversized)):
            self.assertEqual(self.request("/v1/current", data=data)[0], 413)
        for token, status in (("bad", 401), ("agent", 403), ("owner", 400)):
            for body in (b'{"lat":"omit"}', b"omit", b'[{"value":"omit"}]'):
                code, error = self.request("/v1/current", token=token, data=body)
                self.assertEqual(code, status)
                self.assertNotIn("omit", json.dumps(error))
        self.assertEqual(self.request("/v1/current", data=b'{"lat":1,"lon":2}')[0], 200)

    def test_generated_agent_contract_matches_the_snapshot(self):
        code, spec = self.request("/v1/openapi.json", "none")
        self.assertEqual(code, 200)
        path = Path(__file__).resolve().parents[1] / "docs/muse/openapi.json"
        self.assertEqual(spec, json.loads(path.read_text()), "run python scripts/export_openapi.py")
        self.assertEqual(
            set(spec["paths"]),
            {
                "/v1/" + key
                for key in (
                    "search",
                    "visits",
                    "visit/{id}",
                    "ask",
                    "nearby",
                    "places",
                    "media/{id}/preview",
                    "health",
                    "skill",
                )
            },
        )
        self.assertTrue(all(set(p) == {"get"} for p in spec["paths"].values()))
        self.assertNotIn("HTTPValidationError", spec["components"]["schemas"])
        self.assertNotIn("Label", spec["components"]["schemas"])
        for path in ("/docs", "/openapi.json", "/redoc"):
            self.assertEqual(self.request(path)[0], 404)
        code, answer = self.request("/v1/ask?q=grilled+fish", "agent")
        self.assertEqual(code, 200)
        public = api.contract.Answer.model_validate(answer).model_dump(mode="json", exclude_unset=True)
        self.assertEqual(answer, public)
        self.assertEqual(answer["results"][0]["place"]["name"], "Synthetic Grill")

    def test_read_only_ask_omits_private_fields_at_every_level(self):
        response = {
            "status": "answered", "answer": "One card", "evidence": {"checkins": [123]}, "private": "omit",
            "agent": {"used": True, "trace": [{"step": "tool", "args": "omit"}]},
            "results": [{"visit_id": 3, "checkin": {"name": "omit", "gap_s": 12}, "review": {"choice": "omit"},
                         "place": {"name": "Public choice", "rejected": "omit", "place_id": 4},
                         "dishes": [{"name": "Tea", "basis": "menu", "private": "omit"}], "media": [7]}],
        }
        with patch("crumbs.agent.run_agent", return_value=response):
            path = "/v1/ask?q=tea&agent=1"
            code, answer = self.request(path, "agent")
            self.assertEqual(code, 200)
            self.assertNotIn("omit", json.dumps(answer))
            self.assertNotIn("evidence", answer)
            self.assertEqual(answer["results"], [{"visit_id": 3, "place": {"name": "Public choice"},
                                                  "dishes": [{"name": "Tea", "basis": "menu"}], "media": [7]}])
            self.assertEqual(answer["agent"]["lookups"], 1)
            self.assertEqual(self.request(path), (200, response))

    def test_restricted_reads_match_the_schema_and_hide_precise_stop_distances(self):
        for path, model in (("search?category=food", api.contract.SearchResults),
                            ("visits", api.contract.Visits), ("visit/1", api.contract.VisitDetails),
                            ("places?q=Grill", api.contract.Places),
                            ("nearby?lat=35.01&lon=135.77", api.contract.Nearby)):
            with self.subTest(path=path):
                code, limited = self.request("/v1/" + path, "agent")
                self.assertEqual(code, 200)
                self.assertEqual(limited, model.model_validate(limited).model_dump(mode="json", exclude_unset=True))
        for token, tier in (("agent", 2), ("owner", 1), ("owner", 2)):
            _, single = self.request(f"/v1/visit/1?tier={tier}", token)
            _, near = self.request(f"/v1/anchor?name=Grill&tier={tier}", token)
            stop = single["visit"]
            candidate, = single["place_candidates"]
            anchor = near["visits"][0]["candidates"][0]
            dwell, = single["stay_matches"]
            self.assertEqual(candidate["name"], anchor["name"])
            self.assertEqual(dwell["time_relation"], "overlap")
            if token == "owner" and tier == 2:
                self.assertEqual(stop["center_lat"], 35.0116)
                self.assertEqual((candidate["distance_m"], anchor["distance_m"], dwell["center_distance_m"]),
                                 (40, 40, 42.35))
            else:
                self.assertEqual(stop["center_lat"], 35.01)
                self.assertNotIn("boundary_source", stop)
                self.assertNotIn("distance_m", candidate)
                self.assertNotIn("distance_m", anchor)
                self.assertEqual(dwell, {"time_relation": "overlap"})

    def test_file_preview_requires_owner_exact_type_and_current_confirmation(self):
        path = "/v1/imports/file?source=foursquare"
        headers = {"Content-Type": "application/octet-stream"}
        body = json.dumps([checkin(11, "omit")]).encode() + b" " * 70000
        self.assertEqual(self.request(path, "bad", b"invalid", headers)[0], 401)
        self.assertEqual(self.request(path, "agent", b"invalid", headers)[0], 403)
        self.assertEqual(self.request(path, data=b"{}")[0], 415)
        self.assertEqual(self.request("/v1/current", data=b"{}", extra=headers)[0], 415)
        self.assertEqual(self.request(path, data=body, extra={**headers, "Content-Encoding": "gzip"})[0], 415)
        self.assertEqual(self.request(path + "&source=tripit", data=body, extra=headers)[0], 400)
        self.assertEqual(self.request(path, data=b"omit", extra=headers)[0], 400)
        self.assertEqual(self.request(path, data=body, extra={**headers, "X-Crumbs-Confirm": "omit"})[0], 400)
        with patch.object(api.guard, "MAX_FILE", 64):
            for data in (b"x" * 65, [b"x" * 60, b"y" * 5]):
                self.assertEqual(self.request(path, data=data, extra=headers)[0], 413)
        code, result = self.request(path, data=[body[:20], body[20:]], extra=headers)
        self.assertEqual((code, result["state"], result["writes"]), (200, "preview", 1))
        self.assertNotIn("omit", json.dumps(result))
        self.assertFalse(self.request("/v1/imports?source=foursquare")[1]["items"])
        headers["X-Crumbs-Confirm"] = result["confirm"]
        self.assertEqual(self.request(path, data=body + b" ", extra=headers)[0], 409)
        self.assertFalse(self.request("/v1/imports?source=foursquare")[1]["items"])
        code, result = self.request(path, data=body, extra=headers)
        self.assertEqual((code, result["state"], result["writes"]), (200, "saved", 1))
        self.assertNotIn("confirm", result)
        self.assertEqual(self.request(path, data=body, extra=headers)[0], 409)
        self.assertEqual(len(self.request("/v1/imports?source=foursquare")[1]["items"]), 1)

    def test_file_preview_reserves_writer_slot_and_releases_on_failure(self):
        path = "/v1/imports/file?source=foursquare"
        headers = {"Content-Type": "application/octet-stream"}
        body = json.dumps([checkin(2)]).encode()
        started, release = Event(), Event()

        def wait(*args):
            started.set()
            release.wait(5)
            raise RuntimeError("omit")

        with patch("crumbs.sources.files.import_file", side_effect=wait), ThreadPoolExecutor(1) as worker:
            first = worker.submit(self.request, path, "owner", body, headers)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.request("/v1/rebuild", data=b'{"scope":"derived"}')[0], 409)
                self.assertEqual(self.request("/v1/sync/foursquare", data=b'{"scope":"checkins"}')[0], 409)
                self.assertEqual(self.request(path, data=body, extra=headers)[0], 409)
                self.assertEqual(self.request("/v1/visits")[0], 200)
            finally:
                release.set()
            code, result = first.result()
            self.assertEqual(code, 503)
            self.assertNotIn("omit", json.dumps(result))
        self.assertEqual(self.request(path, data=body, extra=headers)[0], 200)

    def test_agent_concurrency_does_not_block_regular_reads(self):
        gate, release = Barrier(5, timeout=4), Event()

        def slow(*args, **kwargs):
            gate.wait()
            self.assertTrue(release.wait(5))
            return {"status": "unknown", "answer": "No matches", "results": []}

        with patch("crumbs.agent.run_agent", side_effect=slow), ThreadPoolExecutor(4) as workers:
            pending = [workers.submit(self.request, "/v1/ask?q=test&agent=1") for _ in range(4)]
            try:
                gate.wait()
                code, reply = self.request("/v1/visits")
                self.assertEqual((code, len(reply["visits"])), (200, 3))
                self.assertTrue(all(not f.done() for f in pending))
            finally:
                release.set()
            self.assertTrue(all(f.result()[0] == 200 for f in pending))
