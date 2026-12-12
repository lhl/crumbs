"""Offline cross-provider identity evidence from the local place directory."""
from collections import Counter, defaultdict
import json

from . import names, places, runs

ALGO = "place-links-v1(100m-id,50m-name,100m-ambiguity)"
IDENTITY_M = 100
SUGGEST_M = 50


def source_ids(conn):
    """Current Overture records that credit Foursquare for the entire feature.

    Discard superseded extracts and property-level attributions. The same
    provider ID may appear on more than one directory row, or vice versa.
    Both ambiguities matter when interpreting an apparent identity match.
    """
    ids = defaultdict(set)
    for pid, attribution in conn.execute(
            """SELECT s.place_id, s.attribution_json FROM place_sources s
               JOIN places p ON p.id=s.place_id WHERE p.source='overture'
               AND s.attribution_json LIKE '%foursquare%'
               AND s.import_id=(SELECT max(t.import_id) FROM place_sources t WHERE t.place_id=s.place_id)"""):
        for source in json.loads(attribution).get("sources") or ():
            if (isinstance(source, dict) and source.get("dataset") == "Foursquare"
                    and source.get("property") in ("", None) and isinstance(source.get("record_id"), str)
                    and source["record_id"]):
                ids[source["record_id"]].add(pid)
    return dict(ids)


def _by_id(conn, rows, pids, reverse):
    """Check all current observations, including changed venue coordinates."""
    for pid in sorted(pids):
        p = conn.execute("SELECT * FROM places WHERE id=?", (pid,)).fetchone()
        aliases = {names.normalize(n) for n in names.place_names(p)}
        distances = [places.haversine_m(lat, lon, p["lat"], p["lon"])
                     for _, lat, lon in rows if None not in (lat, lon)]
        distance = max(distances, default=None)
        agree = all(names.normalize(n) in aliases for n, _, _ in rows) if all(r[0] for r in rows) else None
        if distance is not None and distance > IDENTITY_M:
            state = "conflict"
        elif len(pids) != 1 or reverse[pid] != 1:
            state = "ambiguous"
        elif len(distances) != len(rows):
            state = "unlocated"
        else:
            state = "linked"
        yield pid, "provider-id", state, distance, agree


def _by_name(conn, rows):
    """Names are hints only. Skip inconsistent observations and short or generic names."""
    if len(rows) != 1:
        return
    (name, lat, lon), = rows
    if not name or None in (lat, lon) or not names.distinctive(names.core(name)):
        return
    strict = names.normalize(name)
    compact = strict.replace(" ", "")
    for d, p in places._within(conn, lat, lon, IDENTITY_M):
        basis = None
        for alias in names.place_names(p):
            norm = names.normalize(alias)
            if norm == strict:
                basis = "name"
                break
            if norm.replace(" ", "") == compact and names.distinctive(names.core(alias)):
                basis = "compact"
        if basis:
            yield p["id"], basis, d


def _links(conn, venues, credits):
    reverse = Counter(pid for pids in credits.values() for pid in pids)
    hints = {}
    contenders = Counter()
    for key, rows in venues.items():
        if key in credits:
            for result in _by_id(conn, rows, credits[key], reverse):
                yield key, *result
            continue
        found = list(_by_name(conn, rows))
        if found:
            hints[key] = found
            contenders.update(pid for pid, _, _ in found)
    for key, found in hints.items():
        if min(d for _, _, d in found) > SUGGEST_M:
            continue
        for pid, basis, distance in found:
            if reverse[pid]:
                state = "conflict"  # Directory credits a different Foursquare ID.
            elif len(found) > 1 or contenders[pid] > 1:
                state = "ambiguous"
            else:
                state = "suggested"
            yield key, pid, basis, state, distance, basis == "name"


def build(conn):
    """Rebuild inferred links atomically. Importing later evidence hides stale links."""
    with runs.run(conn, "place-links", ALGO) as run, conn:
        conn.execute("BEGIN IMMEDIATE")
        rev = conn.execute("SELECT rev FROM place_link_revision").fetchone()[0]
        venues = defaultdict(set)
        for key, name, lat, lon in conn.execute(
                "SELECT venue_id,venue_name,lat,lon FROM checkins WHERE provider='foursquare' AND venue_id IS NOT NULL"):
            venues[key].add((name, lat, lon))
        conn.execute("DELETE FROM place_links")
        counts = Counter()
        for key, pid, basis, state, distance, agree in _links(conn, venues, source_ids(conn) if venues else {}):
            conn.execute("""INSERT INTO place_links
                         (provider,venue_id,place_id,basis,state,distance_m,names_agree,run_id,input_revision)
                         VALUES ('foursquare',?,?,?,?,?,?,?,?)""", (key, pid, basis, state, distance, agree, run.id, rev))
            counts[state] += 1
        run.stats = {"venues": len(venues), "pairs": dict(counts)}
    return run.stats
