"""Owner-only nearby choices, stale signatures and provenance on synthetic stops."""

import json
import os
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from crumbs import api, ask, calibrate, corrections, db, directory_review, reconcile, review
from test_ask_review import build_store
from test_netguard import _Server


def fixture():
    c = sqlite3.connect(":memory:", check_same_thread=False)
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    build_store(c)
    with c:
        for i in range(2, 13):
            c.execute("""INSERT INTO places(id,external_id,name,names_json,source,kind,sector,lat,lon)
                         VALUES(?,?,?,?, 'example','museum','attraction',35.012,135.7681)""",
                      (i, f"omit-{i}", f"Hall {i}", '["水の館","Blue-Hall"]' if i == 12 else "[]"))
        c.execute("""INSERT INTO places(id,external_id,name,source,sector,lat,lon)
                     VALUES(13,'omit-far','Hall 13','example','shop',35.024,135.7681)""")
    return c


class DirectoryReviewTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)

    def test_filter_and_choose_an_unranked_listing(self):
        c = self.c
        before = c.total_changes
        first = directory_review.page(c, 10)
        self.assertEqual((first["total"], first["previous"], first["next"]), (12, None, 10))
        self.assertNotIn("choice", first["items"][0])
        last = directory_review.page(c, 10, offset=first["next"])
        self.assertEqual((last["previous"], last["next"]), (0, None))
        self.assertEqual([p["id"] for p in first["items"] + last["items"]], list(range(1, 13)))
        chosen = last["items"][-1]
        self.assertEqual(set(chosen), {"id", "name", "sector", "kind", "source", "distance_m", "choice"})
        self.assertNotIn("omit-", str(first) + str(last))
        for q, alias in (("  ＢＬＵＥ hall  ", "Blue-Hall"), ("の館", "水の館"), ("Hall 12", None)):
            data = directory_review.page(c, 10, q=q, sector="attraction")
            self.assertEqual(data["items"], [chosen | ({"alias": alias} if alias else {})])
        self.assertEqual(directory_review.page(c, 10, sector="shop")["total"], 0)
        self.assertEqual(directory_review.page(c, 10, q="Hall", sector="food")["total"], 0)
        self.assertEqual(c.total_changes, before)
        self.assertFalse(c.in_transaction)
        result = review.answer_question(c, 10, "select", choice=chosen["choice"])
        self.assertEqual(result["visit"]["place"]["name"], "Hall 12")
        self.assertEqual(result["visit"]["place"]["status"], "confirmed")
        record = json.loads(c.execute("SELECT answer_json FROM corrections").fetchone()[0])
        self.assertEqual((record["selection_source"], record["sector"], record["directory_source"]),
                         ("directory", "attraction", "example"))
        self.assertEqual((record["selected_place_id"], record["asked_place_id"]), (12, 1))
        self.assertNotIn("choice", record)
        self.assertEqual(calibrate.progress(c)["answers"], 0)
        self.assertEqual(c.execute("SELECT count(*) FROM visit_place_candidates").fetchone()[0], 1)
        with self.assertRaises(LookupError):
            directory_review.page(c, 10)
        with c:
            c.execute("DELETE FROM review_questions")
            c.execute("DELETE FROM visit_resolutions")
            corrections.reproject(c, reconcile.ALGO)
        self.assertEqual(ask.visit_place(c, 1), result["visit"]["place"])

    def test_question_stop_listing_and_archive_bindings(self):
        c = self.c
        choice = directory_review.page(c, 10, q="Hall 12")["items"][0]["choice"]
        other = fixture()
        self.addCleanup(other.close)
        for conn, qid, submitted in ((c, 11, choice), (other, 10, choice), (c, 10, "名" * 64)):
            with self.assertRaises(ValueError):
                review.answer_question(conn, qid, "select", choice=submitted)
        for sql in ("UPDATE places SET name='Changed' WHERE id=12",
                    "UPDATE places SET names_json='[]' WHERE id=12",
                    "UPDATE places SET lat=35.01201 WHERE id=12",
                    "UPDATE places SET sector='shop' WHERE id=12",
                    "UPDATE places SET external_id='omit-new' WHERE id=12",
                    "UPDATE visits SET center_lat=35.01161 WHERE id=1",
                    "UPDATE visits SET center_lat=NULL WHERE id=1",
                    "DELETE FROM visit_media WHERE visit_id=1",
                    "UPDATE visits SET started_at='2025-11-24 11:59:59' WHERE id=1",
                    "DELETE FROM places WHERE id=12"):
            with self.subTest(sql=sql):
                c.execute(sql)
                with self.assertRaises(ValueError):
                    review.answer_question(c, 10, "select", choice=choice)
                # The failed answer rolls back our uncommitted simulated change too.
                self.assertFalse(c.in_transaction)
                self.assertEqual(directory_review.page(c, 10, q="Hall 12")["items"][0]["choice"], choice)
        self.assertEqual(c.execute("SELECT count(*) FROM corrections").fetchone()[0], 0)

    def test_api_filters_absent_position_and_owner_only(self):
        with patch.dict(os.environ, CRUMBS_API_TOKEN="owner", CRUMBS_AGENT_TOKEN="agent"):
            srv = _Server(api.create_app(self.c))
        self.addCleanup(srv.close)
        def send(path, status=200, user="owner", data=None):
            res, body = srv.request("GET" if data is None else "POST", "/v1/review/" + path,
                                    {"Authorization": f"Bearer {user}", "Content-Type": "application/json"},
                                    json.dumps(data) if data else None)
            self.assertEqual(res.status, status, path)
            self.assertEqual(res.getheader("Cache-Control"), "no-store")
            return json.loads(body)
        route = "10/directory"
        send(route, 401, "wrong")
        send(route, 403, "agent")
        send(route + "?tier=0", 403)
        for query in ("q=a&q=b", "sector=shop&sector=food", "sector=bad", "lat=0", "q=..", "q=" + "a"*121,
                      "offset=-1", "offset=9223372036854775808", "offset=3&offset=4"):
            send(route + "?" + query, 400)
        with self.c:
            self.c.execute("UPDATE visits SET center_lat=NULL WHERE id=2")
        no_position = send("11/directory")
        self.assertFalse(no_position["located"])
        self.assertEqual(no_position["items"], [])
        found = send(route + "?sector=attraction&q=blue")
        choice = found["items"][0]["choice"]
        data = {"answer": "select", "choice": choice}
        send("10", 400, data=data | {"name": "No"})
        send("10", 400, data=data | {"choice": "f" * 64})
        self.assertEqual(send("10", data=data)["visit"]["place"]["place_id"], 12)
        send("10", 400, data=data)
        send(route, 404)
