"""Review queue answers (REC-02 corrections): the owner confirms, rejects,
or names the place behind a visit.

Question kinds (reconcile.py): `place` (confirm/reject a candidate, or name
another), `sign` (confirm means "yes, the sign names this place": recorded
as a named answer with the sign text), `checkin` (verify the inferred link),
`regroup` and `unknown-food` (name it or skip).

Provenance rule: every answer is recorded in `corrections`, keyed to the
visit's photos so it survives regrouping (corrections.py), and projected
as its own `visit_resolutions` row with created_by='user'. The reconciler's
scored row is never modified, and re-running `reconcile` leaves user rows
and answered questions alone. Each question accepts one answer. A fresh question is required to revise it.
"""

import json

from . import calibrate, checkins, corrections
from .ask import _latest_extractions, visit_card

ANSWERS = ("confirm", "reject", "name", "skip")


def open_questions(conn, limit=20, *, kind=None):
    rows = conn.execute(
        """SELECT q.id, q.visit_id, q.question, q.kind, q.subject, q.media_id FROM review_questions q
           JOIN visits v ON v.id = q.visit_id
           WHERE q.status = 'open' AND (? IS NULL OR q.kind = ?)
           ORDER BY COALESCE(q.priority, 0) DESC, v.started_at DESC, q.id LIMIT ?""",
        (kind, kind, max(0, min(100, limit)))).fetchall()
    ex = _latest_extractions(conn, [r["visit_id"] for r in rows])
    return [{"question_id": r["id"], "question": r["question"], "kind": r["kind"], "subject": r["subject"],
             "visit": visit_card(conn, r["visit_id"], ex, [r["media_id"]] if r["media_id"] else [])}
            for r in rows]


def answer_question(conn, question_id: int, answer: str, name: str | None = None) -> dict:
    if answer not in ANSWERS:
        raise ValueError(f"answer must be one of {', '.join(ANSWERS)}")
    # Claim the exact question under the write lock. A concurrent answer,
    # regroup, or reconciliation must win or lose the entire transaction.
    with conn:
        claimed = conn.execute(
            "UPDATE review_questions SET status = 'answered' WHERE id = ? AND status = 'open'",
            (question_id,))
        if not claimed.rowcount:
            raise ValueError("no such question or already answered, refresh review")
        q = conn.execute("SELECT * FROM review_questions WHERE id = ?", (question_id,)).fetchone()
        top = q["place_id"]
        record = {"question_id": question_id, "answer": answer, "kind": q["kind"],
                  "asked_place_id": top, "subject": q["subject"]}
        if q["kind"] == "checkin":
            ref = checkins.evidence(conn, q["visit_id"])
            if not ref or ref["id"] != q["checkin_id"] or ref["name"] != q["subject"]:
                raise ValueError("check-in changed, refresh review")
            record["checkin_id"] = ref["id"]
        if q["kind"] in ("sign", "checkin") and answer == "confirm":
            answer, name = "name", q["subject"]
            record["confirmed_" + q["kind"]] = True
        elif q["kind"] in ("sign", "checkin") and answer == "reject":
            record["rejected_" + q["kind"]] = q["checkin_id"] or True
            answer = "skip"

        if answer in ("confirm", "reject"):
            if q["kind"] != "place" or top is None:
                raise ValueError("this question has no candidate place to confirm or reject; answer 'name' instead")
            current = conn.execute(
                "SELECT top_place_id FROM visit_resolutions WHERE visit_id = ? AND created_by != 'user' "
                "ORDER BY id DESC LIMIT 1", (q["visit_id"],)).fetchone()
            if not current or current[0] != top:
                raise ValueError("candidate changed, refresh review")
        elif answer == "name":
            if not isinstance(name, str) or not name.strip():
                raise ValueError("answer 'name' needs a non-empty name")
            record["name"] = name.strip()[:200]
            top = None
        payload = json.dumps(record, ensure_ascii=False)
        corrections.record(conn, q["visit_id"], answer, record, place_id=top, question=q["question"])
        if answer != "skip":
            conn.execute(
                "INSERT OR REPLACE INTO visit_resolutions "
                "(visit_id, top_place_id, status, tier, reasons_json, created_by) VALUES (?, ?, ?, 'user', ?, 'user')",
                (q["visit_id"], top, corrections.ANSWER_STATUS[answer], payload))
        conn.execute("UPDATE review_questions SET status = ?, answer = ? WHERE id = ?",
                     ("skipped" if record["answer"] == "skip" else "answered", payload, question_id))
        card = visit_card(conn, q["visit_id"])
    return {"ok": True, "question_id": question_id, "answer": record["answer"], "visit": card}


def inbox(conn, *, kind=None):
    """The owner's next question, supporting candidates and recent answers."""
    with conn:
        conn.execute("BEGIN")
        queue = open_questions(conn, 1, kind=kind)
        counts = dict(conn.execute("SELECT status, count(*) FROM review_questions GROUP BY status"))
        by_kind = dict(conn.execute("SELECT COALESCE(kind, 'other'), count(*) FROM review_questions "
                                    "WHERE status = 'open' GROUP BY COALESCE(kind, 'other')"))
        calibration = calibrate.progress(conn)
        question = queue[0] if queue else None
        if question:
            card = question["visit"]
            vid = card["visit_id"]
            # A regrouping question can concern a stop with no food or text.
            card["media"] = list(dict.fromkeys(card["media"] + corrections.visit_media_ids(conn, vid)))[:8]
            question["candidates"] = [dict(r) for r in conn.execute(
                """SELECT p.id, p.name, p.source, MIN(c.distance_m) AS distance_m,
                          GROUP_CONCAT(DISTINCT c.evidence) AS evidence
                   FROM visit_place_candidates c JOIN places p ON p.id = c.place_id
                   WHERE c.visit_id = ? GROUP BY p.id
                   ORDER BY p.id IS ? DESC, distance_m, p.id LIMIT 5""",
                (vid, card["review"]["place_id"] if card["review"] else None))]
        history = []
        for r in conn.execute(
                """SELECT c.status, c.question, c.created_at, c.answer_json, p.name
                   FROM corrections c LEFT JOIN places p ON p.id = c.place_id
                   WHERE c.target = 'visit_place' ORDER BY c.id DESC LIMIT 20"""):
            answer = json.loads(r["answer_json"])
            status = "rejected sign" if answer.get("rejected_sign") else r["status"]
            history.append({"status": "rejected check-in" if answer.get("rejected_checkin") else status,
                            "name": answer.get("name") or answer.get("subject") or r["name"],
                            "question": r["question"], "created_at": r["created_at"]})
    return {"question": question, "counts": counts, "history": history,
            "open_by_kind": by_kind, "calibration": calibration}
