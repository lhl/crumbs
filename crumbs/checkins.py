"""Compare camera stops to independent check-ins without training on the answers.

A time and distance overlap is evidence for a link. It is never an owner
confirmation. Exclude both kinds of ambiguity from benchmark denominators.
"""

from collections import Counter, defaultdict
from datetime import timedelta

from .names import normalize, place_names
from .places import haversine_m
from .timeutil import utc_naive

WINDOW_MIN = 30
RADIUS_M = 150
IDENTITY_M = 100


def matches(conn):
    """Return plausible associations and counts, independent of model guesses."""
    window = timedelta(minutes=WINDOW_MIN)
    by_visit = defaultdict(list)
    by_checkin = Counter()
    for v in conn.execute(
            "SELECT id,started_utc,ended_utc,center_lat,center_lon FROM visits "
            "WHERE started_utc IS NOT NULL AND ended_utc IS NOT NULL AND center_lat IS NOT NULL "
            "AND center_lon IS NOT NULL"):
        start, end = utc_naive(v["started_utc"]), utc_naive(v["ended_utc"])
        limits = [(t.replace(tzinfo=None)).isoformat(" ") for t in (start - window, end + window)]
        for r in conn.execute(
                "SELECT * FROM checkins WHERE checked_utc BETWEEN ? AND ? AND lat IS NOT NULL "
                "AND lon IS NOT NULL AND venue_name IS NOT NULL AND venue_id IS NOT NULL", limits):
            distance = haversine_m(v["center_lat"], v["center_lon"], r["lat"], r["lon"])
            if distance > RADIUS_M:
                continue
            at = utc_naive(r["checked_utc"])
            gap = max(start - at, at - end, timedelta()).total_seconds()
            by_visit[v["id"]].append({**dict(r), "distance_m": round(distance, 1), "gap_s": gap})
            by_checkin[r["id"]] += 1

    unique = {}
    for vid, rows in by_visit.items():
        venues = {(r["provider"], r["venue_id"]) for r in rows}
        if len(venues) == 1 and all(by_checkin[r["id"]] == 1 for r in rows):
            unique[vid] = min(rows, key=lambda r: (r["gap_s"], r["distance_m"], r["id"]))
    return unique, by_visit


def agrees(place, checkin):
    """Conservative proxy for cross-provider identity, including alternate names."""
    name = normalize(checkin["venue_name"])
    return bool(name and haversine_m(place["lat"], place["lon"], checkin["lat"], checkin["lon"]) <= IDENTITY_M
                and name in {normalize(n) for n in place_names(place)})


def evaluate(conn):
    unique, touched = matches(conn)
    food = {r[0] for r in conn.execute(
        """SELECT DISTINCT vm.visit_id FROM visit_media vm JOIN current_classification c
           ON c.media_id=vm.media_id WHERE json_extract(c.labels_json,'$.category')='food'""")}
    metrics = {"all": Counter(), "food": Counter()}
    for vid, ref in unique.items():
        candidates = conn.execute(
            """SELECT DISTINCT p.id,p.name,p.names_json,p.lat,p.lon FROM visit_place_candidates vc
               JOIN places p ON p.id=vc.place_id WHERE vc.visit_id=? AND vc.evidence IN ('gps','signage-text')""",
            (vid,)).fetchall()
        hits = {p["id"] for p in candidates if agrees(p, ref)}
        r = conn.execute("SELECT top_place_id,status FROM visit_resolutions WHERE visit_id=? "
                         "AND created_by LIKE 'reconcile-%' ORDER BY id DESC LIMIT 1", (vid,)).fetchone()
        accepted = bool(r and r["status"] in ("candidate-weak", "candidate-strong"))
        strong = bool(r and r["status"] == "candidate-strong")
        hit = bool(r and r["top_place_id"] in hits)
        for key in (["all", "food"] if vid in food else ["all"]):
            metrics[key].update(references=1, with_candidates=bool(candidates), candidate_hits=bool(hits),
                                top_hits=hit, answered=accepted, answer_hits=accepted and hit,
                                strong=strong, strong_hits=strong and hit)

    def report(m):
        def ratio(a, b):
            return round(m[a] / m[b], 4) if m[b] else None

        return {"references": m["references"], "with_candidates": m["with_candidates"],
                "candidate_recall": ratio("candidate_hits", "references"),
                "top1_agreement": ratio("top_hits", "references"),
                "abstentions": m["references"] - m["answered"],
                "answered_agreement": ratio("answer_hits", "answered"),
                "strong": m["strong"], "strong_agreement": ratio("strong_hits", "strong")}

    return {"checkins": conn.execute("SELECT count(*) FROM checkins").fetchone()[0],
            "ambiguous_visits": len(touched) - len(unique), "window_min": WINDOW_MIN,
            "radius_m": RADIUS_M, "identity_m": IDENTITY_M,
            **{k: report(v) for k, v in metrics.items()}}
