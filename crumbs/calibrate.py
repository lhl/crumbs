"""Fit reconcile's evidence weights from owner answers (AUDIT BUG-14).

Only a confirmation or rejection of a specific registry candidate
supplies a binary label. A typed name might be the same place under an
alias. A check-in or sign answer concerns a different source of evidence.

Each example is that candidate's evidence features as reconcile computes
them now (reconcile.candidate_features). A logistic regression with an L2
prior pulls each weight toward its hand-set value, so a few answers adjust
the weights a little and many answers can move them far. Points are
logit x POINTS_PER_LOGIT. The tier thresholds correspond to model
probabilities of 50% and STRONG_P. Empirical reliability can differ.

Fitting requires MIN_ANSWERS examples and both classes. `apply` stores
the set in `reconcile_weights` and marks it active for future runs.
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
ALGO = "calibrate-v2(explicit-judgments,logistic,l2-to-hand)"


def _judged(conn):
    """Count a stop once even if several signals support the judged listing."""
    return conn.execute(
        """SELECT v.*, u.status AS owner_status, u.top_place_id AS reviewed_place
           FROM visit_resolutions u JOIN visits v ON v.id = u.visit_id
           WHERE u.created_by = 'user' AND u.status IN ('confirmed', 'rejected')
             AND v.center_lat IS NOT NULL AND v.center_lon IS NOT NULL
             AND EXISTS (
                 SELECT 1 FROM visit_place_candidates c JOIN places p ON p.id = c.place_id
                 WHERE c.visit_id = v.id AND c.place_id = u.top_place_id
             ) ORDER BY v.id""").fetchall()


def _summary(labels: list[int]) -> dict:
    count = len(labels)
    yes = sum(labels)
    needed = max(MIN_ANSWERS - count, int(yes in (0, count)))
    return {"answers": count, "positives": yes, "negatives": count - yes,
            "min_answers": MIN_ANSWERS, "needed": needed, "ready": needed == 0}


def progress(conn) -> dict:
    """Return eligibility without scanning the GPS track or fitting any weights."""
    return _summary([int(r["owner_status"] == "confirmed") for r in _judged(conn)])


def examples(conn) -> list[tuple[dict, int]]:
    from .locations import _track

    rows = _judged(conn)
    if not rows:
        return []
    track = _track(conn)
    ts_list = [p[0] for p in track]
    out = []
    for v in rows:
        feats, _ = candidate_features(conn, v, track, ts_list)
        out.append((feats[v["reviewed_place"]], int(v["owner_status"] == "confirmed")))
    return out


def _matrix(exs):
    X = np.array([[float(f[k]) for k in FEATURES] for f, _ in exs])
    y = np.array([float(lbl) for _, lbl in exs])
    return X, y


def fit(conn, exs=None) -> dict:
    exs = examples(conn) if exs is None else exs
    report = _summary([lbl for _, lbl in exs])
    if not report["ready"]:
        report["status"] = "insufficient"
        report["note"] = (f"Fitting needs at least {MIN_ANSWERS} candidate judgments including "
                          "both confirmations and rejections. Active weights unchanged.")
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
                  note="These figures measure fit on the training examples only.")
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
