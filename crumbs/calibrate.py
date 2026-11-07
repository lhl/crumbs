"""Fit reconcile's evidence weights from owner answers (AUDIT BUG-14).

The hackathon weights (reconcile.HAND_WEIGHTS) were set by hand. Owner
answers to review questions are the ground truth for place resolution:

- confirmed: the reconciler's top candidate was right (positive example);
- rejected: it was wrong (negative);
- named another place: the top candidate, if any, was wrong (negative).

Each example is that candidate's evidence features as reconcile computes
them now (reconcile.candidate_features). A logistic regression with an L2
prior pulls each weight toward its hand-set value, so a few answers adjust
the weights a little and many answers can move them far. Points are
logit x POINTS_PER_LOGIT; `weak_min` is the 50% point and `strong_min` the
STRONG_P point, so tiers keep their meaning ("more likely right than not",
"right STRONG_P of the time").

Until MIN_ANSWERS examples exist, `fit` reports how many more are needed
and changes nothing. `apply` stores the set in `reconcile_weights` and
marks it active; `reconcile` then uses it (its runs record which set).
Check-ins (FEAT-SRC-01) are the next source of examples.
"""

import json
import math

import numpy as np

from .reconcile import HAND_WEIGHTS, candidate_features

FEATURES = ["signage", "gps", "stay_overlap", "stay_near", "track", "food"]
MIN_ANSWERS = 30
POINTS_PER_LOGIT = 10.0
STRONG_P = 0.8
PRIOR_STRENGTH = 1.0
ALGO = "calibrate-v1(logistic,l2-to-hand)"


def examples(conn) -> list[tuple[dict, int]]:
    from .locations import _track

    track = _track(conn)
    ts_list = [p[0] for p in track]
    out = []
    rows = conn.execute(
        """SELECT u.visit_id, u.status, u.top_place_id AS user_place,
                  (SELECT r.top_place_id FROM visit_resolutions r WHERE r.visit_id = u.visit_id
                     AND r.created_by != 'user' ORDER BY r.id DESC LIMIT 1) AS algo_place
           FROM visit_resolutions u WHERE u.created_by = 'user'""").fetchall()
    for r in rows:
        place = r["user_place"] if r["status"] in ("confirmed", "rejected") else r["algo_place"]
        if place is None:
            continue
        label = 1 if r["status"] == "confirmed" else 0
        v = conn.execute("SELECT * FROM visits WHERE id = ?", (r["visit_id"],)).fetchone()
        if v is None or v["center_lat"] is None:
            continue
        feats, _ = candidate_features(conn, v, track, ts_list)
        if place in feats:
            out.append((feats[place], label))
    return out


def _matrix(exs):
    X = np.array([[float(f[k]) for k in FEATURES] for f, _ in exs])
    y = np.array([float(lbl) for _, lbl in exs])
    return X, y


def fit(conn, exs=None) -> dict:
    exs = examples(conn) if exs is None else exs
    report = {"answers": len(exs), "positives": int(sum(lbl for _, lbl in exs)), "min_answers": MIN_ANSWERS}
    if len(exs) < MIN_ANSWERS or report["positives"] in (0, len(exs)):
        report["status"] = "insufficient"
        report["note"] = (f"need {max(0, MIN_ANSWERS - len(exs))} more owner answers (with both confirmations "
                          "and rejections) before weights can be fitted; hand-set weights stay in use")
        return report
    X, y = _matrix(exs)
    prior = np.array([HAND_WEIGHTS[k] / POINTS_PER_LOGIT for k in FEATURES])
    w = prior.copy()
    b = -HAND_WEIGHTS["weak_min"] / POINTS_PER_LOGIT
    lam = PRIOR_STRENGTH
    for _ in range(5000):  # plain gradient descent: small, dependency-free, deterministic
        z = X @ w + b
        p = 1 / (1 + np.exp(-z))
        gw = X.T @ (p - y) / len(y) + lam * (w - prior) / len(y)
        gb = float(np.mean(p - y))
        w -= 0.5 * gw
        b -= 0.5 * gb
    p = 1 / (1 + np.exp(-(X @ w + b)))
    weights = {k: round(float(w[i] * POINTS_PER_LOGIT), 2) for i, k in enumerate(FEATURES)}
    weights["weak_min"] = round(-b * POINTS_PER_LOGIT, 2)
    weights["strong_min"] = round((math.log(STRONG_P / (1 - STRONG_P)) - b) * POINTS_PER_LOGIT, 2)
    weights["strong_margin"] = HAND_WEIGHTS["strong_margin"]
    logloss = float(-np.mean(y * np.log(p + 1e-9) + (1 - y) * np.log(1 - p + 1e-9)))
    report.update(status="fitted", weights=weights, log_loss=round(logloss, 4),
                  accuracy=round(float(np.mean((p >= 0.5) == (y == 1))), 3),
                  note="in-sample figures; they rise with more answers and check-ins")
    return report


def apply(conn, report: dict) -> int:
    if report.get("status") != "fitted":
        raise ValueError("nothing to apply: " + report.get("note", "not fitted"))
    with conn:
        conn.execute("UPDATE reconcile_weights SET active = 0")
        cur = conn.execute(
            "INSERT INTO reconcile_weights (weights_json, answers, metrics_json, active, created_by) VALUES (?, ?, ?, 1, ?)",
            (json.dumps(report["weights"]), report["answers"],
             json.dumps({k: report[k] for k in ("log_loss", "accuracy", "positives")}), ALGO))
    return cur.lastrowid


def reset(conn) -> None:
    """Go back to the hand-set weights (fitted sets are kept, inactive)."""
    with conn:
        conn.execute("UPDATE reconcile_weights SET active = 0")
