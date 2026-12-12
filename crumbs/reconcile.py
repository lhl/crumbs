"""Visit reconciliation (REC-02 v2): evidence scoring and a ranked review queue.

For each visit, every place candidate is scored from independent evidence
kinds (weights in `HAND_WEIGHTS`, or the active fitted set, see calibrate.py):
  signage-text match (name read from the visit's own photos)
  dwell stay overlapping / near the visit, candidate near its center
  location track present within 250 m during the visit
  GPS proximity of candidate to visit center (scaled 0..1 within 300 m)
  visit has food evidence
Nothing here *confirms* a place: the best outcome is `candidate-strong`.
Confirmation comes from a check-in, a signage match the user accepts, or
the user. Every score is stored with its reasons so the decision is
auditable.

Review questions (AUDIT BUG-15) are generated for every visit that could
use one, then ranked, and only the top QUESTION_BUDGET stay open:
- ``place``: a food visit whose best candidate is not strong;
- ``unknown-food``: a food visit with no candidate place at all;
- ``sign``: a visit with a name read on a sign/menu/receipt that matched
  no cached place ("was this <name>?"; works without any place data).
priority = uncertainty x log2(1 + photos) x (1 + 0.5 log2(visits sharing
the candidate)), where uncertainty is highest for a close call between
candidates and lowest near a confident score; a place many visits point to
matters more, but one answer settles one visit, so the open set holds at
most one question per candidate place and one per sign text. Answered or
skipped visits stay settled until the owner requests another review.
Only automatically ranked questions are subject to the queue budget.
"""

import json
import math
from collections import Counter

from . import checkins
from .locations import _track, haversine_m, track_position_at
from .names import core, specific
from .timeutil import utc_ms

ALGO = "reconcile-v2(evidence-score,ranked-queue)"
PREFIX = "reconcile-"
QUESTION_BUDGET = 50
OWNER_REQUEST = "owner-review"
OWNER_PRIORITY = 1_000_000

# Hand-set at the hackathon (AUDIT BUG-14: never calibrated). `crumbs
# calibrate` fits replacements from owner answers once there are enough.
HAND_WEIGHTS = {
    "signage": 50.0, "stay_overlap": 25.0, "stay_near": 15.0, "track": 10.0, "gps": 20.0, "food": 5.0,
    "strong_min": 45.0, "strong_margin": 10.0, "weak_min": 30.0,
}


def active_weights(conn) -> tuple[dict, str]:
    row = conn.execute("SELECT id, weights_json FROM reconcile_weights WHERE active = 1 ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return dict(HAND_WEIGHTS), "hand"
    return {**HAND_WEIGHTS, **json.loads(row[1])}, f"set{row[0]}"


def _track_near_visit(track, ts_list, v) -> float:
    """Minimum distance (m) from the visit center to the track during the
    visit's UTC window (+-30 min), sampled every 5 min; inf if no coverage."""
    if v["started_utc"] is None:
        return float("inf")
    a = utc_ms(v["started_utc"]) - 1800_000
    b = utc_ms(v["ended_utc"]) + 1800_000
    best = float("inf")
    t = a
    while t <= b:
        pos = track_position_at(track, ts_list, t)
        if pos:
            best = min(best, haversine_m(v["center_lat"], v["center_lon"], pos[0], pos[1]))
        t += 300_000
    return best


def candidate_features(conn, v, track, ts_list) -> tuple[dict, dict]:
    """Evidence features for each candidate place of one visit, and visit-level facts."""
    cands = conn.execute(
        """SELECT vc.place_id, vc.distance_m, vc.evidence, p.name, p.lat, p.lon FROM visit_place_candidates vc
           JOIN places p ON p.id = vc.place_id WHERE vc.visit_id = ?""", (v["id"],)).fetchall()
    stay = conn.execute(
        """SELECT s.center_lat, s.center_lon, vs.time_relation FROM visit_stays vs
           JOIN stays s ON s.id = vs.stay_id WHERE vs.visit_id = ? ORDER BY vs.center_distance_m LIMIT 1""",
        (v["id"],)).fetchone()
    track_d = _track_near_visit(track, ts_list, v)
    (food_n,) = conn.execute(
        """SELECT COUNT(*) FROM visit_media vm JOIN current_classification c ON c.media_id = vm.media_id
           WHERE vm.visit_id = ? AND json_extract(c.labels_json, '$.category') = 'food'""", (v["id"],)).fetchone()
    feats: dict[int, dict] = {}
    for c in cands:
        f = feats.setdefault(c["place_id"], {"name": c["name"], "signage": 0, "gps": 0.0, "gps_m": None,
                                             "stay_overlap": 0, "stay_near": 0, "track": 0, "food": int(food_n > 0)})
        if c["evidence"] == "signage-text":
            f["signage"] = 1
        if c["evidence"] == "gps":
            f["gps"] = max(f["gps"], max(0.0, 1.0 - c["distance_m"] / 300.0))
            f["gps_m"] = c["distance_m"]
        if stay is not None and haversine_m(stay["center_lat"], stay["center_lon"], c["lat"], c["lon"]) <= 150:
            f["stay_overlap" if stay["time_relation"] == "overlap" else "stay_near"] = 1
        f["track"] = int(track_d <= 250)
    return feats, {"food_photos": food_n, "track_d": track_d}


def score(f: dict, w: dict) -> tuple[float, list[str]]:
    s, why = 0.0, []
    if f["signage"]:
        s += w["signage"]
        why.append(f"signage-text name match (+{w['signage']:.0f})")
    if f["gps"]:
        pts = w["gps"] * f["gps"]
        s += pts
        why.append(f"gps {f['gps_m']:.0f} m (+{pts:.0f})")
    for k, label in (("stay_overlap", "dwell stay overlap"), ("stay_near", "dwell stay near"),
                     ("track", "track present <=250 m"), ("food", "food photo in visit")):
        if f[k]:
            s += w[k]
            why.append(f"{label} (+{w[k]:.0f})")
    return s, why


def tier(top: float | None, second: float, w: dict) -> tuple[str, str]:
    if top is not None and top >= w["strong_min"] and top - second >= w["strong_margin"]:
        return "candidate-strong", "strong"
    if top is not None and top >= w["weak_min"]:
        return "candidate-weak", "medium"
    return "unknown", "weak"


def uncertainty(top: float | None, second: float, w: dict) -> float:
    """1.0 for a coin flip, falling toward 0 for a confident score either way."""
    if top is None:
        return 0.6  # nothing to compare: an open question, but not a close call
    margin = max(0.0, top - second)
    closeness = math.exp(-margin / max(w["strong_margin"], 1.0))
    distance = abs(top - (w["weak_min"] + w["strong_min"]) / 2) / max(w["strong_min"], 1.0)
    return max(0.05, min(1.0, 0.5 * closeness + 0.5 * math.exp(-2 * distance)))


def _unmatched_sign(conn, visit_id: int):
    """A name read in this visit's photos that matched no cached place."""
    for mid, data in conn.execute(
            """SELECT e.media_id, e.data_json FROM visit_media vm JOIN current_extraction e ON e.media_id = vm.media_id
               WHERE vm.visit_id = ? ORDER BY e.media_id""", (visit_id,)):
        if conn.execute("SELECT 1 FROM photo_place_matches WHERE media_id = ? LIMIT 1", (mid,)).fetchone():
            continue
        for c in json.loads(data).get("place_name_candidates", []):
            name = (c.get("name") or "").strip()
            if specific(core(name)) and c.get("basis") in (None, "signage", "menu", "receipt"):
                return mid, name
    return None


def current_candidate(conn, visit_id):
    return conn.execute(
        """SELECT p.id, p.name FROM places p WHERE p.id=(
               SELECT top_place_id FROM visit_resolutions
               WHERE visit_id=?1 AND created_by!='user' ORDER BY id DESC LIMIT 1
           ) AND EXISTS (SELECT 1 FROM visit_place_candidates c WHERE c.visit_id=?1 AND c.place_id=p.id)""",
        (visit_id,)).fetchone()


def owner_question(conn, visit_id: int, revision: int) -> int:
    """Reopen against today's evidence, even for a stop outside the ranked queue."""
    top = current_candidate(conn, visit_id)
    ref = checkins.evidence(conn, visit_id)
    media = place = checkin = subject = None
    if ref and (not top or ref["place_id"] != top["id"]):
        kind, checkin, subject = "checkin", ref["id"], ref["name"]
        text = f"A nearby check-in names “{subject}”. Was that this stop?"
    elif top:
        kind, place, subject = "place", top["id"], top["name"]
        text = f"Was this {subject}?"
    elif sign := _unmatched_sign(conn, visit_id):
        kind, media, subject = "sign", sign[0], sign[1][:200]
        text = f"A photo here reads “{subject[:60]}”. Was that the name of this place?"
    else:
        kind, text = "manual", "Which place do these photos show?"
    row = conn.execute(
        """INSERT OR REPLACE INTO review_questions
           (visit_id,question,kind,priority,place_id,media_id,subject,checkin_id,created_by)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (visit_id, text, kind, OWNER_PRIORITY + revision, place, media, subject, checkin, OWNER_REQUEST))
    return row.lastrowid


def reconcile_all(conn, budget: int = QUESTION_BUDGET) -> dict:
    from . import runs

    w, wid = active_weights(conn)
    with runs.run(conn, "reconcile", ALGO, {"budget": budget, "weights": wid}) as r:
        r.stats = _reconcile(conn, w, budget)
        r.stats["weights"] = wid
    return r.stats


def _reconcile(conn, w: dict, budget: int) -> dict:
    track = _track(conn)
    ts_list = [p[0] for p in track]
    own, params = "created_by LIKE ?", (PREFIX + "%",)
    conn.execute(f"DELETE FROM visit_resolutions WHERE {own}", params)
    conn.execute(f"DELETE FROM review_questions WHERE {own} AND status = 'open'", params)
    settled = {r[0] for r in conn.execute("SELECT visit_id FROM review_questions")}
    settled |= {r[0] for r in conn.execute("SELECT visit_id FROM visit_resolutions WHERE created_by = 'user'")}

    links = checkins.link(conn)
    visits = conn.execute("SELECT * FROM visits ORDER BY started_utc").fetchall()
    stats = Counter(visits=len(visits))
    asks = []
    for v in visits:
        if v["center_lat"] is None:
            conn.execute("INSERT OR REPLACE INTO visit_resolutions (visit_id, status, tier, reasons_json, created_by) "
                         "VALUES (?, 'unknown', 'weak', ?, ?)", (v["id"], json.dumps(["no GPS center"]), ALGO))
            stats["unknown"] += 1
            continue
        feats, facts = candidate_features(conn, v, track, ts_list)
        ranked = []
        for pid, f in feats.items():
            s, why = score(f, w)
            ranked.append({"place_id": pid, "name": f["name"], "score": round(s, 1), "why": why})
        ranked.sort(key=lambda x: -x["score"])
        top = ranked[0] if ranked else None
        second = ranked[1]["score"] if len(ranked) > 1 else 0.0
        status, tier_ = tier(top["score"] if top else None, second, w)
        stats[status] += 1
        conn.execute(
            "INSERT OR REPLACE INTO visit_resolutions (visit_id, top_place_id, status, tier, reasons_json, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (v["id"], top["place_id"] if top else None, status, tier_,
             json.dumps({"ranked": ranked[:3], "track_min_distance_m": None if facts["track_d"] == float("inf")
                         else round(facts["track_d"])}, ensure_ascii=False), ALGO))
        if v["id"] in settled:
            continue
        photos = v["photo_count"] or 1
        ref = checkins.evidence(conn, v["id"])
        if ref and (not top or ref["place_id"] != top["place_id"]):
            asks.append({"visit_id": v["id"], "kind": "checkin", "place_id": None, "media_id": None,
                         "checkin_id": ref["id"], "subject": ref["name"], "photos": photos,
                         "u": 1.0 if status == "candidate-strong" else 0.65,
                         "question": f"A nearby check-in names “{ref['name']}”. Was that this stop?"})
            continue
        if status == "candidate-strong":
            continue
        if facts["food_photos"] and top:
            asks.append({"visit_id": v["id"], "kind": "place", "place_id": top["place_id"], "media_id": None,
                         "subject": top["name"],
                         "u": uncertainty(top["score"], second, w), "photos": photos,
                         "question": f"Was this {top['name']} ({top['why'][0] if top['why'] else 'nearby candidate'}), "
                                     "another nearby place, or somewhere else?"})
            continue
        sign = _unmatched_sign(conn, v["id"])
        if sign:
            asks.append({"visit_id": v["id"], "kind": "sign", "place_id": None, "media_id": sign[0], "u": 0.7,
                         "subject": sign[1][:200],
                         "photos": photos, "question": f"A photo here reads “{sign[1][:60]}”. "
                                                       "Was that the name of this place?"})
        elif facts["food_photos"]:
            asks.append({"visit_id": v["id"], "kind": "unknown-food", "place_id": None, "media_id": None, "u": 0.6,
                         "subject": None,
                         "photos": photos, "question": "You took food photos here, but no restaurant nearby is "
                                                       "known. Do you remember the place?"})

    # Regrouping restores the requests before map candidates and check-in
    # links exist. Refresh them only after the new evidence is available.
    requests = conn.execute("SELECT visit_id,priority FROM review_questions WHERE created_by=? AND status='open'",
                            (OWNER_REQUEST,)).fetchall()
    for vid, priority in requests:
        owner_question(conn, vid, int(priority) - OWNER_PRIORITY)
    shared = Counter(a["place_id"] for a in asks if a["place_id"])
    for a in asks:
        bonus = 1 + 0.5 * math.log2(shared[a["place_id"]]) if a["place_id"] else 1.0
        a["priority"] = round(a["u"] * math.log2(1 + a["photos"]) * bonus, 4)
    asks.sort(key=lambda a: (-a["priority"], a["visit_id"]))
    chosen, seen = [], set()
    for a in asks:
        if len(chosen) >= budget:
            break
        key = ("place", a["place_id"]) if a["place_id"] else ("sign", core(a["subject"])) if a["kind"] == "sign" else None
        if key is not None and key in seen:
            continue
        if key is not None:
            seen.add(key)
        chosen.append(a)
    for a in chosen:
        conn.execute(
            "INSERT OR REPLACE INTO review_questions (visit_id, question, kind, priority, place_id, media_id, subject, "
            "checkin_id, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (a["visit_id"], a["question"], a["kind"], a["priority"], a["place_id"], a["media_id"], a["subject"],
             a.get("checkin_id"), ALGO))
    out: dict = {k: stats[k] for k in ("visits", "candidate-strong", "candidate-weak", "unknown")}
    out.update(checkins=links, questions_eligible=len(asks), questions_open=len(chosen),
               eligible_by_kind=dict(Counter(a["kind"] for a in asks)),
               open_by_kind=dict(Counter(a["kind"] for a in chosen)))
    return out
