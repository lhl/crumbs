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


ALGO = "checkin-v1(30min,150m,unique-stop-and-venue)"


def link(conn):
    """Rebuild only inferred links. Check-ins never enter the independent GPS score."""
    unique, touched = matches(conn)
    conn.execute("DELETE FROM visit_checkins")
    for vid, ref in unique.items():
        candidates = conn.execute(
            """SELECT DISTINCT p.id,p.name,p.names_json,p.lat,p.lon FROM visit_place_candidates vc
               JOIN places p ON p.id=vc.place_id WHERE vc.visit_id=?""", (vid,))
        ids = [p["id"] for p in candidates if agrees(p, ref)]
        conn.execute(
            "INSERT INTO visit_checkins(visit_id,checkin_id,place_id,distance_m,gap_s,created_by) "
            "VALUES (?,?,?,?,?,?)", (vid, ref["id"], ids[0] if len(ids) == 1 else None,
                                     ref["distance_m"], ref["gap_s"], ALGO))
    return {"linked": len(unique), "ambiguous_visits": len(touched) - len(unique)}


def evidence(conn, visit_id):
    row = conn.execute(
        """SELECT c.id, c.venue_name AS name, l.place_id, l.distance_m, l.gap_s,
                  p.name AS alternative
           FROM visit_checkins l JOIN checkins c ON c.id=l.checkin_id
           LEFT JOIN visit_resolutions r ON r.visit_id=l.visit_id AND r.created_by LIKE 'reconcile-%'
                AND r.status IN ('candidate-strong', 'candidate-weak')
           LEFT JOIN places p ON p.id=r.top_place_id AND p.id IS NOT l.place_id
           WHERE l.visit_id=? AND NOT EXISTS (
              SELECT 1 FROM review_questions q WHERE q.visit_id=l.visit_id
              AND json_extract(q.answer,'$.rejected_checkin')=c.id)""", (visit_id,)).fetchone()
    return dict(row) if row else None


PAGE_SIZE = 40


def timeline(conn, params):
    conn.execute("SAVEPOINT checkin_read")
    try:
        return _timeline(conn, params)
    finally:
        conn.execute("RELEASE checkin_read")


def _timeline(conn, params):
    """Bounded owner-only pages, including observations outside the photo timeline.

    Search casefolded text in one pass over the latest observations. Only local
    IDs leave the database. Repeat counts use provider venue identity, never a
    same-name guess about branches.
    """
    from .foursquare import coverage

    if any(key not in ("offset", "year", "q", "venue_at") or len(values) != 1
           for key, values in params.items()):
        raise ValueError("Expected offset, year, q or venue_at")
    query = params.get("q", [""])[0].strip().casefold()
    year = params.get("year", [""])[0]
    if len(query) > 200 or (year and (not year.isascii() or not year.isdigit() or len(year) != 4)):
        raise ValueError("Expected a four-digit year and at most 200 search characters")
    offset = int(params.get("offset", ["0"])[0])
    if not 0 <= offset < 2**63:
        raise ValueError("Invalid offset")
    venue = None
    if "venue_at" in params:
        key = int(params["venue_at"][0])
        if not 0 < key < 2**63:
            raise ValueError("Invalid check-in ID")
        row = conn.execute("SELECT venue_id FROM checkins WHERE provider='foursquare' AND id=?", (key,)).fetchone()
        if not row or not row[0]:
            raise LookupError("Venue no longer available. Refresh check-ins.")
        venue = row[0]

    years, venues, page = set(), Counter(), []
    total = 0
    for r in conn.execute(
            """SELECT c.id,c.venue_id,c.venue_name,c.category,c.offset_min,c.checked_utc,l.visit_id,
                      datetime(c.checked_utc,printf('%+d minutes',coalesce(c.offset_min,0))) AS displayed
               FROM checkins c LEFT JOIN visit_checkins l ON l.checkin_id=c.id
               WHERE c.provider='foursquare' ORDER BY c.checked_utc DESC,c.id DESC"""):
        if r["venue_id"]:
            venues[r["venue_id"]] += 1
        stamp = r["displayed"] or r["checked_utc"]
        years.add(stamp[:4])
        if (venue and r["venue_id"] != venue) or (year and stamp[:4] != year):
            continue
        if query and not any(query in (field or "").casefold() for field in (r["venue_name"], r["category"], stamp)):
            continue
        if offset <= total < offset + PAGE_SIZE:
            page.append(r)
        total += 1

    results = []
    for r in page:
        visit = r["visit_id"]
        if visit is not None:
            link = evidence(conn, visit)
            if not link or link["id"] != r["id"]:
                visit = None
        results.append({"id": r["id"], "name": r["venue_name"], "category": r["category"],
                        "time": r["displayed"] or r["checked_utc"],
                        "offset_min": r["offset_min"] if r["displayed"] else None,
                        "at_venue": venues.get(r["venue_id"]), "visit_id": visit})
    return {"sync": coverage(conn), "years": sorted(years, reverse=True), "total": total, "items": results,
            "next": offset + PAGE_SIZE if offset + PAGE_SIZE < total else None,
            "previous": max(0, offset - PAGE_SIZE) if offset else None}
