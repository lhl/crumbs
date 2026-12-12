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
from crumbs import api, db, foursquare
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

    def request(self, data=None, *, role="owner", status=200):
        request = Request(self.base + "/v1/sync/foursquare", json.dumps(data).encode() if data is not None else None,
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
