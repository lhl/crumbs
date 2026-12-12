"""Validate closed category scores and check food probability calibration offline."""

from .labels import CATEGORIES


def distribution(value):
    """Allow rounded JSONL exports, without normalizing malformed scores."""
    if (not isinstance(value, dict) or "food" not in value or len(value) < 2
            or set(value) - {*CATEGORIES, "unknown"}
            or any(type(x) not in (int, float) or not 0 <= x <= 1 for x in value.values())
            or abs(sum(value.values()) - 1) > 0.001):
        raise ValueError("Expected a finite distribution over known categories including food")
    return value


def food_scores(truth, scores):
    rows = [(scores[mid]["food"], int(t == "food")) for mid, t in truth.items() if mid in scores]
    return binary(rows, len(truth), rate_key="food_rate")


def binary(rows, total, *, rate_key="positive_rate"):
    """Brier score and five fixed reliability bins. Missing scores are counted separately."""
    groups = [[] for _ in range(5)]
    for p, y in rows:
        groups[min(int(p * 5), 4)].append((p, y))
    bins = []
    for i, group in enumerate(groups):
        n = len(group)
        if n:
            positives = sum(y for _, y in group)
            bins.append({"range": [i / 5, (i + 1) / 5], "count": n, "positives": positives,
                         "mean_score": round(sum(p for p, _ in group) / n, 4),
                         rate_key: round(positives / n, 4)})
    return {"scored": len(rows), "missing": total - len(rows),
            "positives": sum(y for _, y in rows),
            "brier": round(sum((p - y) ** 2 for p, y in rows) / len(rows), 5) if rows else None,
            "bins": bins}
