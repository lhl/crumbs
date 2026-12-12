"""Core reconstruction stages over a synthetic store: regrouping keeps user
answers (AUDIT BUG-01) and product reads ignore comparator models
(BUG-03/04). Time handling is in test_time.py."""
import json
import sqlite3
import unittest

from crumbs import db
from synth import finish_photos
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
    finish_photos(c, 540)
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
            c.execute("INSERT INTO visit_place_candidates (visit_id,place_id,distance_m,evidence,score,created_by) "
                      "VALUES (?,1,0,'gps',1,'synthetic')", (vid,))
            c.execute("INSERT INTO visit_resolutions (visit_id,top_place_id,status,tier,reasons_json,created_by) "
                      "VALUES (?,1,'candidate-weak','medium','{}',?)", (vid, QUESTION_ALGO))
            c.execute("INSERT INTO review_questions (visit_id,question,created_by,kind,place_id) VALUES (?,?,?,'place',1)",
                      (vid, f"Was visit {vid} Synthetic Grill?", QUESTION_ALGO))
        c.commit()
        q1, q2 = [r[0] for r in c.execute("SELECT id FROM review_questions ORDER BY id")]
        result = answer_question(c, q1, "confirm")
        self.assertEqual(result["visit"]["place"]["status"], "confirmed")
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


class StayTests(unittest.TestCase):
    """Dwell stays v2 (AUDIT BUG-16) on a synthetic track."""

    @staticmethod
    def track(spec):
        from crumbs.timeutil import utc_ms
        return [(utc_ms(ts), lat, lon) for ts, lat, lon in spec]

    def test_one_noisy_fix_does_not_split_a_stay(self):
        from crumbs.locations import dwell_clusters
        pts = self.track([("2025-01-01 10:00:00", 35.0, 135.0), ("2025-01-01 10:10:00", 35.0001, 135.0),
                          ("2025-01-01 10:15:00", 35.02, 135.0),  # one bad fix, 2 km away
                          ("2025-01-01 10:20:00", 35.0, 135.0001), ("2025-01-01 10:40:00", 35.0, 135.0)])
        self.assertEqual([len(c) for c in dwell_clusters(pts)], [4])

    def test_two_points_away_end_it_and_start_the_next(self):
        from crumbs.locations import dwell_clusters
        pts = self.track([("2025-01-01 10:00:00", 35.0, 135.0), ("2025-01-01 10:30:00", 35.0, 135.0),
                          ("2025-01-01 10:40:00", 35.02, 135.0), ("2025-01-01 10:50:00", 35.0201, 135.0),
                          ("2025-01-01 11:20:00", 35.0201, 135.0001)])
        self.assertEqual([len(c) for c in dwell_clusters(pts)], [2, 3])

    def test_a_quiet_night_is_one_overnight_stay(self):
        from datetime import datetime
        from crumbs.locations import dwell_clusters, is_overnight
        pts = self.track([("2025-01-01 12:00:00", 35.0, 135.0), ("2025-01-01 22:00:00", 35.0, 135.0001)])  # 10 h silent
        self.assertEqual([len(c) for c in dwell_clusters(pts)], [2])
        self.assertTrue(is_overnight(datetime(2025, 1, 1, 21, 0), datetime(2025, 1, 2, 8, 0)))
        self.assertFalse(is_overnight(datetime(2025, 1, 1, 9, 0), datetime(2025, 1, 1, 18, 0)))
        pts = self.track([("2025-01-01 08:00:00", 35.0, 135.0), ("2025-01-01 21:00:00", 35.0, 135.0)])  # 13 h silent
        self.assertEqual([len(c) for c in dwell_clusters(pts)], [1, 1])


class CurrentLocationTests(unittest.TestCase):
    """POST /v1/current is persisted (AUDIT BUG-21)."""

    def test_latest_survives_a_new_connection_view(self):
        from datetime import datetime, timezone
        from crumbs import current
        c = _store()
        self.assertIsNone(current.latest(c))
        t = datetime(2025, 1, 1, 3, 0, tzinfo=timezone.utc)
        current.record(c, 35.0, 135.0, 12.0, now=t)
        current.record(c, 35.1, 135.1, None, now=t.replace(hour=4))
        here = current.latest(c, now=t.replace(hour=4, minute=1))
        self.assertEqual((here["lat"], here["as_of"], here["age_s"]), (35.1, "2025-01-01T04:00:00Z", 60))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM source_imports WHERE kind='device'").fetchone()[0], 1)
