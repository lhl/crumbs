"""Core reconstruction stages over a synthetic store: regrouping keeps user
answers (AUDIT BUG-01), timestamps convert to UTC consistently (BUG-06), and
product reads ignore comparator models (BUG-03/04)."""
import json
import sqlite3
import unittest
import unittest.mock
from datetime import datetime, timezone

from crumbs import db, timeutil
from crumbs.group import group_all
from crumbs.reconcile import ALGO as QUESTION_ALGO
from crumbs.review import answer_question


def _store():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_schema(c)
    c.execute("INSERT INTO source_imports (kind,scope,source_ref) VALUES ('photos','synthetic','synthetic')")
    c.execute("INSERT INTO places (id,external_id,name,kind,lat,lon,source) VALUES "
              "(1,'synthetic:1','Synthetic Grill','restaurant',35.0,135.0,'synthetic')")
    # Two days of photos, three per day, plus one on day three.
    for mid, ts in enumerate(["2025-01-01 12:00:00", "2025-01-01 12:10:00", "2025-01-01 12:20:00",
                              "2025-01-02 19:00:00", "2025-01-02 19:05:00", "2025-01-02 19:10:00",
                              "2025-01-03 09:00:00"], start=1):
        c.execute("INSERT INTO media_items (id,content_hash,source_path,rel_path,captured_at,gps_lat,gps_lon,import_id) "
                  "VALUES (?,?,'synthetic','synthetic.jpg',?,35.0,135.0,1)", (mid, f"h{mid}", ts))
    c.commit()
    return c


def _visit_of(c, media_id):
    return c.execute("SELECT visit_id FROM visit_media WHERE media_id = ?", (media_id,)).fetchone()[0]


class RegroupKeepsCorrectionsTests(unittest.TestCase):
    def test_confirm_and_skip_survive_two_regroups(self):
        c = _store()
        group_all(c)
        v1, v2 = _visit_of(c, 1), _visit_of(c, 4)
        for vid in (v1, v2):
            c.execute("INSERT INTO visit_resolutions (visit_id,top_place_id,status,tier,reasons_json,created_by) "
                      "VALUES (?,1,'candidate-weak','medium','{}',?)", (vid, QUESTION_ALGO))
            c.execute("INSERT INTO review_questions (visit_id,question,created_by) VALUES (?,?,?)",
                      (vid, f"Was visit {vid} Synthetic Grill?", QUESTION_ALGO))
        c.commit()
        q1, q2 = [r[0] for r in c.execute("SELECT id FROM review_questions ORDER BY id")]
        with unittest.mock.patch("crumbs.review.visit_card", return_value={}):
            answer_question(c, q1, "confirm")
            answer_question(c, q2, "skip")
        self.assertEqual(c.execute("SELECT COUNT(*) FROM corrections").fetchone()[0], 2)

        for _ in range(2):
            out = group_all(c)
            self.assertEqual(out["user_corrections"], {"corrections": 2, "projected": 2, "orphaned": 0})
        n1, n2 = _visit_of(c, 1), _visit_of(c, 4)
        # Visit rows were deleted and re-created (SQLite may reuse the ids);
        # the answers below come back only through `corrections`.
        user = c.execute("SELECT visit_id, top_place_id, status FROM visit_resolutions WHERE created_by='user'").fetchall()
        self.assertEqual([tuple(r) for r in user], [(n1, 1, "confirmed")])
        qs = {r["visit_id"]: r["status"] for r in c.execute("SELECT visit_id, status FROM review_questions")}
        self.assertEqual(qs, {n1: "answered", n2: "skipped"})

    def test_legacy_user_rows_are_backfilled_before_regroup(self):
        c = _store()
        group_all(c)
        vid = _visit_of(c, 1)
        c.execute("INSERT INTO visit_resolutions (visit_id,top_place_id,status,tier,reasons_json,created_by) "
                  "VALUES (?,1,'confirmed','user','{}','user')", (vid,))
        c.execute("INSERT INTO review_questions (visit_id,question,status,answer,created_by) "
                  "VALUES (?,'q','answered','{}',?)", (vid, QUESTION_ALGO))
        c.commit()
        group_all(c)
        row = c.execute("SELECT visit_id, status FROM visit_resolutions WHERE created_by='user'").fetchone()
        self.assertEqual(tuple(row), (_visit_of(c, 1), "confirmed"))


class TimeTests(unittest.TestCase):
    def test_naive_subtracts_camera_offset(self):
        self.assertEqual(timeutil.to_utc("2025-01-01 12:00:00", 9), datetime(2025, 1, 1, 3, tzinfo=timezone.utc))

    def test_aware_keeps_its_instant_and_ignores_estimate(self):
        for est in (0, 9, -5):
            self.assertEqual(timeutil.to_utc("2025-01-01T12:00:00+09:00", est),
                             datetime(2025, 1, 1, 3, tzinfo=timezone.utc))

    def test_fractional_offset(self):
        self.assertEqual(timeutil.epoch_ms("2025-01-01 12:00:00", 5.5),
                         int(datetime(2025, 1, 1, 6, 30, tzinfo=timezone.utc).timestamp() * 1000))


class ProductionViewTests(unittest.TestCase):
    def test_comparator_rows_never_reach_current_views(self):
        c = _store()
        rows = [("muse-glimmer-30b", "food"), ("pe-core-l14-336", "personal"), ("glimmer-de", "trip")]
        for model, cat in rows:
            c.execute("INSERT INTO classifications (media_id,model,checkpoint,labels_json) VALUES (1,?,'x',?)",
                      (model, json.dumps({"category": cat})))
            c.execute("INSERT INTO extractions (media_id,model,checkpoint,data_json) VALUES (1,?,'x',?)",
                      (model, json.dumps({"visible_text": cat})))
        cat = c.execute("SELECT json_extract(labels_json,'$.category') FROM current_classification WHERE media_id=1").fetchall()
        text = c.execute("SELECT json_extract(data_json,'$.visible_text') FROM current_extraction WHERE media_id=1").fetchall()
        self.assertEqual(([r[0] for r in cat], [r[0] for r in text]), (["food"], ["food"]))


if __name__ == "__main__":
    unittest.main()
