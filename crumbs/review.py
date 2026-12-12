"""Review queue answers (REC-02 corrections): the owner confirms, rejects,
or names the place behind a visit.

Question kinds (reconcile.py): `place` (confirm/reject a candidate, or name
another), `sign` (confirm means "yes, the sign names this place": recorded
as a named answer with the sign text), `unknown-food` (name it or skip).

Provenance rule: every answer is recorded in `corrections`, keyed to the
visit's photos so it survives regrouping (corrections.py), and projected
as its own `visit_resolutions` row with created_by='user'. The reconciler's
scored row is never modified, and re-running `reconcile` leaves user rows
and answered questions alone. Each question accepts one answer. A fresh question is required to revise it.
"""

import json

from . import corrections
from .ask import _latest_extractions, visit_card

ANSWERS = ("confirm", "reject", "name", "skip")


def open_questions(conn, limit=20):
    rows = conn.execute(
        """SELECT q.id, q.visit_id, q.question, q.kind, q.subject, q.media_id FROM review_questions q
           JOIN visits v ON v.id = q.visit_id
           WHERE q.status = 'open' ORDER BY COALESCE(q.priority, 0) DESC, v.started_at DESC, q.id LIMIT ?""",
        (max(0, min(100, limit)),)).fetchall()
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
        if q["kind"] == "sign" and answer == "confirm":
            answer, name = "name", q["subject"]
            record["confirmed_sign"] = True
        elif q["kind"] == "sign" and answer == "reject":
            record["rejected_sign"] = True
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
