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
from collections import defaultdict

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
    return _examples(conn, _judged(conn))


def _examples(conn, rows) -> list[tuple[dict, int]]:
    from .locations import _track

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


def _weights(X, y):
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
    weights = {k: round(float(w[i] * POINTS_PER_LOGIT), 2) for i, k in enumerate(FEATURES)}
    weights["weak_min"] = round(-b * POINTS_PER_LOGIT, 2)
    weights["strong_min"] = round((math.log(STRONG_P / (1 - STRONG_P)) - b) * POINTS_PER_LOGIT, 2)
    weights["strong_margin"] = HAND_WEIGHTS["strong_margin"]
    return weights


def _logits(X, weights):
    # Use the rounded values an applied set actually stores.
    return (X @ [weights[k] for k in FEATURES] - weights["weak_min"]) / POINTS_PER_LOGIT


def _metrics(y, logits):
    p = 1 / (1 + np.exp(-logits))
    return {"log_loss": round(float(np.mean(np.logaddexp(0, logits) - y * logits)), 4),
            "brier": round(float(np.mean((p - y) ** 2)), 4),
            "accuracy": round(float(np.mean((logits >= 0) == (y == 1))), 3)}


def _folds(listings, labels):
    """Keep all answers about one directory listing together.

    Put mixed listings between the two single-answer groups. Each class
    then spans consecutive positions and reaches at least two folds when
    two or more distinct listings have that answer.
    """
    answers = defaultdict(set)
    for listing, label in zip(listings, labels, strict=True):
        answers[listing].add(label)
    ordered = sorted(answers, key=lambda k: (min(answers[k]) + max(answers[k]), k))
    count = min(5, len(ordered))
    fold = {listing: index % count for index, listing in enumerate(ordered)}
    return np.array([fold[k] for k in listings]), count


def _validate(X, y, listings):
    folds, count = _folds(listings, y)
    summary = {"listings": len(set(listings)), "answers": len(listings)}
    for label in (0, 1):
        if len(set(folds[y == label])) < 2:
            return {**summary, "status": "insufficient",
                    "note": "Comparison needs each answer on at least two distinct listings."}
    predicted = np.empty_like(y)
    for fold in range(count):
        test = folds == fold
        weights = _weights(X[~test], y[~test])
        predicted[test] = _logits(X[test], weights)
    return {**summary, "status": "compared", "folds": count, "hand": _metrics(y, _logits(X, HAND_WEIGHTS)),
            "fitted": _metrics(y, predicted)}


def fit(conn, exs=None) -> dict:
    rows = _judged(conn) if exs is None else []
    exs = _examples(conn, rows) if exs is None else exs
    report = _summary([lbl for _, lbl in exs])
    if not report["ready"]:
        report["status"] = "insufficient"
        report["note"] = (f"Fitting needs at least {MIN_ANSWERS} candidate judgments including "
                          "both confirmations and rejections. Active weights unchanged.")
        return report
    X, y = _matrix(exs)
    weights = _weights(X, y)
    report.update(status="fitted", weights=weights, **_metrics(y, _logits(X, weights)),
                  note="Top-level scores use training answers. Scores cover individual candidate judgments only.")
    if rows:
        report["held_out"] = _validate(X, y, [row["reviewed_place"] for row in rows])
    return report


def apply(conn, report: dict) -> int:
    if report.get("status") != "fitted":
        raise ValueError("nothing to apply: " + report.get("note", "not fitted"))
    with conn:
        conn.execute("UPDATE reconcile_weights SET active = 0")
        cur = conn.execute(
            "INSERT INTO reconcile_weights (weights_json, answers, metrics_json, active, created_by) VALUES (?, ?, ?, 1, ?)",
            (json.dumps(report["weights"]), report["answers"],
             json.dumps({k: report[k] for k in ("log_loss", "accuracy", "brier", "positives", "held_out")
                         if k in report}), ALGO))
    return cur.lastrowid


def reset(conn) -> None:
    """Go back to the hand-set weights (fitted sets are kept, inactive)."""
    with conn:
        conn.execute("UPDATE reconcile_weights SET active = 0")
