"""Earlier check-ins as clues to a later camera stop, independent of its own check-in."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import timedelta
from sqlite3 import Row
from typing import NamedTuple

from . import checkins, geo, names
from .timeutil import utc_naive

RADII_M = (25, 50, 100, checkins.RADIUS_M)
GAP = timedelta(days=1)


class Prior(NamedTuple):
    distance: float
    row: Row
    name_match: bool


def _observations(conn, bounds=None):
    where = "AND lat BETWEEN ? AND ?" if bounds else ""
    return conn.execute(f"""
        SELECT id,venue_id,venue_name,lat,lon,checked_utc,
               date(checked_utc,printf('%+d minutes',offset_min)) AS day
        FROM checkins WHERE provider='foursquare' AND offset_min IS NOT NULL
            AND venue_id IS NOT NULL AND venue_name IS NOT NULL AND lat IS NOT NULL
            AND lon IS NOT NULL {where} ORDER BY lat""", bounds or ())


def earlier(conn, visit, *, index=None):
    """Return individual earlier observations, including repeated dates, ordered by distance."""
    lat, lon = visit["center_lat"], visit["center_lon"]
    if lat is None or lon is None or not visit["started_utc"] or not visit["local_date"]:
        return []
    cutoff = utc_naive(visit["started_utc"]) - GAP
    delta, _ = geo.angular_radius(lat, max(RADII_M))
    low, high = lat - delta, lat + delta
    if index is None:
        rows = _observations(conn, (low, high))
    else:
        lats, observations = index
        rows = observations[bisect_left(lats, low):bisect_right(lats, high)]
    readings = None
    found = []
    for r in rows:
        if not r["day"] or r["day"] >= visit["local_date"] or utc_naive(r["checked_utc"]) >= cutoff:
            continue
        distance = geo.haversine_m(lat, lon, r["lat"], r["lon"])
        if distance > max(RADII_M):
            continue
        if readings is None:
            readings = {names.normalize(n) for n in names.photo_names(conn, visit["id"])
                        if names.distinctive(names.core(n))}
        found.append(Prior(distance, r, names.normalize(r["venue_name"]) in readings))
    return sorted(found, key=lambda p: (p.distance, p.row["id"]))


def clues(conn, visit):
    """One dated example per venue. Prefer a matching name, then the most recent observation."""
    groups = defaultdict(list)
    for p in earlier(conn, visit):
        groups[p.row["venue_id"]].append(p)
    examples = []
    for observations in groups.values():
        chosen = max(observations, key=lambda p: (p.name_match, p.row["checked_utc"], -p.distance))
        examples.append({"name": chosen.row["venue_name"], "day": chosen.row["day"],
                         "distance_m": round(chosen.distance), "name_match": chosen.name_match,
                         "dates": len({p.row["day"] for p in observations})})
    examples.sort(key=lambda item: (not item["name_match"], item["distance_m"], item["name"]))
    return {"venues": len(examples), "examples": examples[:5], "radius_m": max(RADII_M)}


def _scores(priors, radius, target, directory):
    venues = defaultdict(list)
    for prior in priors:
        if prior.distance <= radius:
            venues[prior.row["venue_id"]].append(prior)
    by_distance = sorted(venues, key=lambda k: venues[k][0].distance)
    by_frequency = sorted(by_distance, key=lambda k: -len({p.row["day"] for p in venues[k]}))
    by_recency = sorted(by_distance, key=lambda k: max(p.row["checked_utc"] for p in venues[k]), reverse=True)
    matched = {k for k, rows in venues.items() if any(p.name_match for p in rows)}
    return dict(choices=bool(venues), multiple=len(venues) > 1, same=target in venues,
                additional=target in venues and not directory,
                nearest=target in by_distance[:1], most_dates=target in by_frequency[:1],
                latest=target in by_recency[:1], one_photo_match=len(matched) == 1,
                photo_same=len(matched) == 1 and target in matched)


def evaluate(conn):
    """Count retrieval and top choices. Keep all provider identifiers and locations private."""
    conn.execute("SAVEPOINT evaluate_history")
    try:
        unique, touched = checkins.matches(conn)
        refs = {vid: r for vid, r in unique.items() if r["provider"] == "foursquare"}
        rows = _observations(conn).fetchall()
        index = [r["lat"] for r in rows], rows
        totals = {key: Counter(references=0, directory=0) for key in ("all", "food")}
        fields = _scores([], 0, None, False)
        scores = {key: {str(m): Counter(dict.fromkeys(fields, 0)) for m in RADII_M} for key in totals}
        for vid, ref, candidates, _, food in checkins.evaluation_cases(conn, refs):
            visit = conn.execute("SELECT * FROM visits WHERE id=?", (vid,)).fetchone()
            priors = earlier(conn, visit, index=index)
            directory = any(checkins.agrees(p, ref) for p in candidates)
            groups = ("all", "food") if food else ("all",)
            for key in groups:
                totals[key].update(references=1, directory=directory)
            for radius in RADII_M:
                stats = _scores(priors, radius, ref["venue_id"], directory)
                for key in groups:
                    scores[key][str(radius)].update(stats)
        return {"ambiguous_visits": len(touched) - len(unique), "gap_hours": int(GAP.total_seconds() / 3600),
                **{key: {**counts, "radius_m": scores[key]} for key, counts in totals.items()}}
    finally:
        conn.execute("RELEASE evaluate_history")
