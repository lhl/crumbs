"""Coverage of the offline directory around a photo stop.

Lookup uses the camera stop only. A check-in supplies a separate proxy
for evaluation, never the search center, filter or ordering.
"""
from collections import Counter
from typing import get_args

from . import checkins, place_links, places

RADIUS_M = 150
PAGE = 10
SECTORS = get_args(places.Sector)
SCOPES = ("any", "non_food", *SECTORS)


def nearby(conn, lat, lon, sector=None):
    if sector is not None and sector not in SECTORS:
        raise ValueError("Unknown place sector")
    if lat is None or lon is None:
        return []
    return places.places_within(conn, lat, lon, RADIUS_M, sectors=(sector,) if sector else ())


def _measure(rows, matches, shared, covered):
    ids = [p["id"] for p in rows]
    hits = matches.intersection(ids)
    overlap = bool(shared.intersection(ids))
    return dict(available=bool(rows), several=len(rows) > 1, nearest=bool(matches.intersection(ids[:1])),
                first_page=bool(matches.intersection(ids[:PAGE])), strict=bool(hits), multiple_strict=len(hits) > 1,
                additional=bool(hits) and not covered, shared_id=overlap, strict_with_shared_id=overlap and bool(hits))


def _summary():
    fields = _measure([], set(), set(), False)
    return {"references": 0, "existing_strict": 0,
            "sectors": {sector: Counter(dict.fromkeys(fields, 0)) for sector in SCOPES}}


def evaluate(conn):
    """Count stops, including stops without a local listing, under each filter."""
    conn.execute("SAVEPOINT evaluate_directory")
    try:
        refs, touched = checkins.matches(conn)
        credits = place_links.source_ids(conn)
        groups = {kind: _summary() for kind in ("all", "food_photo", "no_food_photo")}
        for vid, ref, candidates, _, food in checkins.evaluation_cases(conn, refs):
            lat, lon = conn.execute("SELECT center_lat,center_lon FROM visits WHERE id=?", (vid,)).fetchone()
            rows = nearby(conn, lat, lon)
            hits = {p["id"] for p in rows if checkins.agrees(p, ref)}
            shared = credits.get(ref["venue_id"], set()) if ref["provider"] == "foursquare" else set()
            covered = any(checkins.agrees(p, ref) for p in candidates)
            scopes = {"any": rows, "non_food": [p for p in rows if p["sector"] != "food"]}
            scopes.update({sector: [p for p in rows if p["sector"] == sector] for sector in SECTORS})
            target = [groups["all"], groups["food_photo" if food else "no_food_photo"]]
            for group in target:
                group["references"] += 1
                group["existing_strict"] += int(covered)
            for scope, listings in scopes.items():
                stats = _measure(listings, hits, shared, covered)
                for group in target:
                    group["sectors"][scope].update(stats)
        return {"radius_m": RADIUS_M, "identity_m": checkins.IDENTITY_M, "page_size": PAGE,
                "ambiguous_visits": len(touched) - len(refs), **groups}
    finally:
        conn.execute("RELEASE evaluate_directory")
