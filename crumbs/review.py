"""Review queue answers (REC-02 corrections): the owner confirms, rejects,
or names the place behind a visit.

Question kinds (reconcile.py): `place` (confirm/reject a candidate, select
another listing or type a name), `sign` (confirm means "yes, the sign names this place": recorded
as a named answer with the sign text), `checkin` (verify the inferred link),
`regroup` and `unknown-food` (name it or skip).

Provenance rule: every answer is recorded in `corrections`, keyed to the
visit's photos so it survives regrouping (corrections.py), and projected
as its own `visit_resolutions` row with created_by='user'. The reconciler's
scored row is never modified, and re-running `reconcile` leaves user rows
and answered questions alone. Each question accepts one answer. A fresh question is required to revise it.
"""

import hmac
import json

from . import calibrate, checkin_overlaps, checkins, corrections, directory_review, reconcile, signage
from .ask import _latest_extractions, visit_card

ANSWERS = ("confirm", "reject", "name", "skip", "select", "link")


def _candidates(conn, visit_id, question_id, top):
    """Bind each alternative to the exact listing, evidence, question and photos shown."""
    rows = conn.execute(
        """SELECT p.id, p.name, p.source, p.external_id, p.lat, p.lon, MIN(c.distance_m) AS distance_m,
                  GROUP_CONCAT(DISTINCT c.evidence) AS evidence
           FROM visit_place_candidates c JOIN places p ON p.id = c.place_id
           WHERE c.visit_id = ? GROUP BY p.id
           ORDER BY p.id IS ? DESC, distance_m IS NULL, distance_m, p.id LIMIT 5""",
        (visit_id, top)).fetchall()
    if not rows:
        return []
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    media = corrections.visit_media_ids(conn, visit_id)
    flags = signage.reading_flags(conn, visit_id)
    result = []
    for row in rows:
        item = {k: row[k] for k in ("id", "name", "source", "distance_m", "evidence")}
        if row["id"] in flags:
            item["reading_flags"] = flags[row["id"]]
        if row["id"] != top:
            binding = [visit_id, question_id, top, media, list(row)]
            if "reading_flags" in item:
                binding.append(item["reading_flags"])
            payload = json.dumps(binding, separators=(",", ":"))
            item["choice"] = hmac.digest(secret, b"review-choice:" + payload.encode(), "sha256").hex()
        result.append(item)
    return result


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


def answer_question(conn, question_id: int, answer: str, name: str | None = None, *, choice=None) -> dict:
    if answer not in ANSWERS:
        raise ValueError(f"answer must be one of {', '.join(ANSWERS)}")
    if (answer in ("select", "link")) != (choice is not None):
        raise ValueError("select one offered candidate or omit the choice")
    if choice is not None and name is not None:
        raise ValueError("choose an option or type a name")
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
            if answer == "confirm":
                record.update(distance_m=ref["distance_m"], gap_s=ref["gap_s"])
        if q["kind"] in ("sign", "checkin") and answer == "confirm":
            answer, name = "name", q["subject"]
            record["confirmed_" + q["kind"]] = True
        elif q["kind"] in ("sign", "checkin") and answer == "reject":
            record["rejected_" + q["kind"]] = q["checkin_id"] or True
            answer = "skip"

        if q["kind"] == "place" and answer in ("confirm", "reject", "select", "link"):
            current = reconcile.current_candidate(conn, q["visit_id"])
            if not current or current[0] != top or (q["subject"] and current[1] != q["subject"]):
                raise ValueError("candidate changed, refresh review")
            # Older questions can lack a subject. Keep the label the owner
            # judged even if a later import renames this directory entry.
            record["subject"] = current["name"]
        if answer == "link":
            item = checkin_overlaps.selected(conn, q["visit_id"], question_id, choice)
            if not item:
                raise ValueError("check-in options changed, refresh review")
            answer, name = "name", item["name"]
            record.update(confirmed_checkin=True, checkin_id=item["id"], distance_m=item["distance_m"],
                          gap_s=item["gap_s"], overlap_reason=item["reason"])
        if answer == "select":
            options = _candidates(conn, q["visit_id"], question_id, top)
            selected = next((p for p in options if p.get("choice") == choice), None)
            if not selected:
                selected = directory_review.selected(conn, q, choice)
                if not selected:
                    raise ValueError("candidate changed, refresh review")
                record.update(selection_source="directory", sector=selected["sector"],
                              distance_m=selected["distance_m"], directory_source=selected["source"])
            top, answer = selected["id"], "confirm"
            record.update(selected_place_id=top, name=selected["name"])
        elif answer in ("confirm", "reject"):
            if q["kind"] != "place" or top is None:
                raise ValueError("this question has no candidate place to confirm or reject; answer 'name' instead")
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


def _editable(conn, row):
    """Offer a change only for the answer still active on these exact photos."""
    if row["status"] in ("reopened", "requested"):
        return None
    media = json.loads(row["media_ids_json"])
    if not media:
        return None
    q = conn.execute(
        """SELECT q.id, q.visit_id FROM visit_media vm JOIN review_questions q ON q.visit_id=vm.visit_id
           WHERE vm.media_id=? AND q.status IN ('answered','skipped') AND q.answer=?
             AND NOT EXISTS (SELECT 1 FROM corrections c WHERE c.target='visit_place'
                             AND c.media_ids_json=? AND c.id>?)""",
        (media[0], row["answer_json"], row["media_ids_json"], row["id"])).fetchone()
    if not q or corrections.visit_media_ids(conn, q["visit_id"]) != media:
        return None
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    basis = [q["id"], q["visit_id"], row["id"], row["answer_json"], media]
    key = hmac.digest(secret, b"reopen:" + json.dumps(basis).encode(), "sha256").hex()
    return q, {"revision": row["id"], "key": key}


def stop_controls(conn, visit_id: int) -> dict:
    """Describe the action available on one owner-only History detail page."""
    q = conn.execute("SELECT * FROM review_questions WHERE visit_id=? ORDER BY id DESC LIMIT 1",
                     (visit_id,)).fetchone()
    if q and q["status"] == "open":
        return {"candidates": _candidates(conn, visit_id, q["id"], q["place_id"])}
    media = corrections.visit_media_ids(conn, visit_id)
    if not media:
        return {}
    if q:
        row = conn.execute(
            """SELECT * FROM corrections WHERE target='visit_place' AND answer_json=?
               AND media_ids_json=? ORDER BY id DESC LIMIT 1""", (q["answer"], json.dumps(media))).fetchone()
        current = _editable(conn, row) if row else None
        return {"reopen": current[1]} if current else {"changed": True}
    if conn.execute("SELECT 1 FROM visit_resolutions WHERE visit_id=? AND created_by='user'", (visit_id,)).fetchone():
        return {"changed": True}
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    key = hmac.digest(secret, b"request-review:" + json.dumps([visit_id, media]).encode(), "sha256").hex()
    return {"request": {"visit_id": visit_id, "key": key}}


def request_review(conn, visit_id: int, key: str) -> dict:
    """Start an owner-directed review, including strong matches and unnamed stops."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        available = stop_controls(conn, visit_id).get("request")
        if not available or available["key"] != key:
            raise ValueError("The stop or question changed. Reopen the evidence.")
        revision = corrections.record(conn, visit_id, "request", {"answer": "request"},
                                      question="Review this stop")
        qid = reconcile.owner_question(conn, visit_id, revision)
    return {"ok": True, "question_id": qid}


def reopen(conn, revision: int, key: str) -> dict:
    """Withdraw the current projection and retain both actions in the durable log."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM corrections WHERE target='visit_place' AND id=?", (revision,)).fetchone()
        current = _editable(conn, row) if row else None
        if not current or current[1]["key"] != key:
            raise ValueError("Answer or photos changed. Refresh Review places.")
        q, _ = current
        vid = q["visit_id"]
        conn.execute("DELETE FROM review_questions WHERE id=?", (q["id"],))
        conn.execute("DELETE FROM visit_resolutions WHERE visit_id=? AND created_by='user'", (vid,))
        new = corrections.record(conn, vid, "reopen", {"answer": "reopen", "previous": revision},
                                 question=row["question"])
        question = reconcile.owner_question(conn, vid, new)
    return {"ok": True, "question_id": question}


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
            question["candidates"] = (
                _candidates(conn, vid, question["question_id"], card["review"]["place_id"])
                if card["review"] else []
            )
            question["other_checkins"] = checkin_overlaps.for_visit(
                conn, vid, question_id=question["question_id"] if card["review"] else None)
        history = []
        for r in conn.execute(
                """SELECT c.*, p.name
                   FROM corrections c LEFT JOIN places p ON p.id = c.place_id
                   WHERE c.target = 'visit_place' ORDER BY c.id DESC LIMIT 20"""):
            answer = json.loads(r["answer_json"])
            editable = _editable(conn, r)
            status = "rejected sign" if answer.get("rejected_sign") else r["status"]
            if answer.get("confirmed_checkin"):
                status = "confirmed check-in"
            elif answer.get("rejected_checkin"):
                status = "rejected check-in"
            history.append({"status": status,
                            "name": answer.get("name") or answer.get("subject") or r["name"],
                            "question": r["question"], "created_at": r["created_at"],
                            "reopen": editable[1] if editable else None})
    return {"question": question, "counts": counts, "history": history,
            "open_by_kind": by_kind, "calibration": calibration}
