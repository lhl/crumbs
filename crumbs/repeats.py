"""Compare visual matches between nearby stops to repeated provider IDs.

Use check-ins only to select and score test cases. At ranking time compare
visits by camera evidence alone. No changes to place guesses or observations.
"""
from collections import Counter, defaultdict
from functools import lru_cache
from typing import NamedTuple

from . import checkins, embed, geo

RADIUS_M = 150
THRESHOLDS = (0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.98)


class _Choice(NamedTuple):
    earlier: int
    distance: float
    cosine: float
    same: bool


def _vectors(conn, visit):
    import numpy as np

    vectors = defaultdict(list)
    for dim, blob in conn.execute("""
        SELECT e.dim,e.vector FROM visit_media vm JOIN embeddings e USING(media_id)
        WHERE vm.visit_id=? AND e.model=?""", (visit, embed.MODEL_LABEL)):
        if (v := embed.unit_vector(dim, blob)) is not None:
            vectors[dim].append(v)
    return {dim: np.stack(rows) for dim, rows in vectors.items()}


def _similarity(left, right):
    """Compare all like-dimension pairs, keeping only the best score."""
    import numpy as np

    def scores():
        for dim in left.keys() & right.keys():
            a, b = left[dim], right[dim]
            for i in range(0, len(a), 128):
                for j in range(0, len(b), 128):
                    yield float(np.einsum("ik,jk->ij", a[i:i+128], b[j:j+128]).max())
    return max(scores(), default=None)


def evaluate(conn):
    """Report the same stop pairs for GPS and visual retrieval, with coverage."""
    conn.execute("SAVEPOINT evaluate_repeats")
    try:
        return _evaluate(conn)
    finally:
        conn.execute("RELEASE evaluate_repeats")


def _evaluate(conn):
    unique, touched = checkins.matches(conn)

    @lru_cache(maxsize=128)
    def vectors(vid):
        return _vectors(conn, vid)

    pairs = Counter()
    rankings = {"all": Counter(), "repeat_with_alternative": Counter()}
    thresholds = {str(t): Counter() for t in THRESHOLDS}
    for visit in conn.execute("SELECT * FROM visits WHERE local_date IS NOT NULL ORDER BY started_utc,id"):
        vid = visit["id"]
        if vid not in unique:
            continue
        ref = unique[vid]
        choices = []
        for distance, prior in geo.visits_within(conn, visit["center_lat"], visit["center_lon"], RADIUS_M):
            other = prior["id"]
            if (other not in unique or not prior["local_date"] or prior["local_date"] == visit["local_date"]
                    or prior["ended_utc"] >= visit["started_utc"] or unique[other]["provider"] != ref["provider"]):
                continue
            same = unique[other]["venue_id"] == ref["venue_id"]
            pairs.update(nearby=1, same=same)
            score = _similarity(vectors(vid), vectors(other))
            if score is None:
                continue
            pairs.update(scored=1, scored_same=same)
            choices.append(_Choice(other, distance, score, same))
            for t in THRESHOLDS:
                if score >= t:
                    thresholds[str(t)].update(scored=1, scored_same=same)
        if choices:
            nearest = min(choices, key=lambda p: (p.distance, p.earlier))
            visual = min(choices, key=lambda p: (-p.cosine, p.distance, p.earlier))
            repeat = any(p.same for p in choices)
            stats = dict(queries=1, repeat_available=repeat, gps_same=nearest.same, visual_same=visual.same,
                         gps_only=nearest.same and not visual.same, visual_only=visual.same and not nearest.same)
            rankings["all"].update(stats)
            if repeat and not all(p.same for p in choices):
                rankings["repeat_with_alternative"].update(stats)

    def ratio(n, d):
        return round(n / d, 4) if d else None

    def report(group):
        return {"pairs": group["scored"], "same": group["scored_same"],
                "agreement": ratio(group["scored_same"], group["scored"]),
                "recall": ratio(group["scored_same"], pairs["scored_same"])}

    keys = ("queries", "repeat_available", "gps_same", "visual_same", "gps_only", "visual_only")
    return {"model": embed.MODEL_LABEL, "radius_m": RADIUS_M, "references": len(unique),
            "ambiguous_visits": len(touched) - len(unique),
            "nearby_pairs": pairs["nearby"], "nearby_same": pairs["same"], "scored": report(pairs),
            "minimum_cosine": {t: report(c) for t, c in thresholds.items()},
            "top1": {name: {k: stats[k] for k in keys} for name, stats in rankings.items()}}
