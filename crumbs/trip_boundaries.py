"""Apply owner decisions to boundaries between consecutive photo stops.

Keys cover complete ordered *inferred* trips. Editing one boundary must not
detach other edits on that trip. A different photo set, stop partition or
clock sequence must not silently inherit the decision.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
import hmac
import json


@dataclass
class Span:
    members: list
    first: str
    last: str
    edited: bool = False


def _key(secret, value):
    payload = json.dumps(value, separators=(",", ":")).encode()
    return hmac.digest(secret, b"trip-boundary:" + payload, "sha256").hex()


def project(conn, inferred: list[Span]) -> list[Span]:
    """Publish a fresh basis and apply exact matches within the caller's transaction."""
    if not inferred:
        return []
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    edits = dict(conn.execute("SELECT boundary_key,decision FROM current_trip_edits WHERE decision!='clear'"))
    photos = defaultdict(list)
    for vid, mid in conn.execute("SELECT visit_id,media_id FROM visit_media ORDER BY visit_id,media_id"):
        photos[vid].append(mid)

    output: list[Span] = []
    basis = []
    prior = end = None
    for span in inferred:
        sequence = [[v["start_utc"], v["end_utc"], v["started_at"], v["ended_at"], photos[v["id"]]]
                    for v in span.members]
        if any(not p[-1] for p in sequence):
            raise ValueError("A generated trip stop needs photo evidence.")
        source = _key(secret, [span.first, span.last, sequence])
        cuts = [0]
        join = False
        for i, v in enumerate(span.members):
            boundary = None
            if prior and end < v["start_utc"]:
                boundary = _key(secret, [prior, source, i])
                if i and edits.get(boundary) == "split":
                    cuts.append(i)
                if not i and edits.get(boundary) == "join":
                    join = True
            basis.append((v["id"], len(basis), source, boundary))
            prior = source
            end = max(end or "", v["end_utc"])
        cuts.append(len(span.members))
        for i, j in zip(cuts, cuts[1:]):
            part = span.members[i:j]
            dates = [v["local_date"] for v in part]
            first = span.first if i == 0 else min(dates)
            last = span.last if j == len(span.members) else max(dates)
            if i == 0 and join:
                previous = output[-1]
                previous.members.extend(part)
                previous.last = last
                previous.edited = True
            else:
                output.append(Span(part, first, last, edited=len(cuts) > 2))
    conn.executemany("INSERT INTO trip_basis(visit_id,position,group_key,boundary_key) VALUES (?,?,?,?)", basis)
    return output


class StaleBoundary(Exception):
    """The published trips or the underlying grouping changed."""


def _state(conn):
    from . import pipeline

    if {"tz", "group", "trips", "stays", "segments"}.intersection(pipeline.stale_stages(conn)):
        raise StaleBoundary
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    revisions = list(map(tuple, conn.execute("""SELECT dataset,revision FROM revisions
        WHERE dataset IN ('trip_edits','trip_basis','trips','trip_visits','trip_names') ORDER BY dataset""")))
    return _key(secret, revisions)


def _pair(conn, key):
    return conn.execute("""
        SELECT l.group_key,r.group_key,a.local_date,b.local_date
        FROM trip_basis r JOIN trip_basis l ON l.position=r.position-1
        JOIN visits a ON a.id=l.visit_id JOIN visits b ON b.id=r.visit_id
        WHERE r.boundary_key=?""", (key,)).fetchone()


def change(conn, key, state, decision):
    """Append one decision and atomically publish the affected trips and legs."""
    from . import pipeline, runs

    if decision not in ("split", "join", "clear"):
        raise ValueError("Invalid trip edit.")
    with runs.atomic(conn) as batch:
        if state != _state(batch):
            raise StaleBoundary
        if decision == "clear":
            prior = batch.execute("""SELECT before_day,after_day,media_ids_json FROM current_trip_edits
                WHERE boundary_key=? AND decision!='clear'""", (key,)).fetchone()
            if not prior:
                raise StaleBoundary
            before, after, photos = prior
        else:
            pair = _pair(batch, key)
            if not pair or (pair[0] == pair[1]) != (decision == "split"):
                raise StaleBoundary
            if batch.execute("SELECT 1 FROM current_trip_edits WHERE boundary_key=? AND decision!='clear'",
                             (key,)).fetchone():
                raise StaleBoundary
            left, right, before, after = pair
            ids = [r[0] for r in batch.execute("""SELECT m.media_id FROM trip_basis b
                JOIN visit_media m ON b.visit_id=m.visit_id WHERE b.group_key IN (?,?) ORDER BY m.media_id""",
                                               (left, right))]
            photos = json.dumps(ids, separators=(",", ":"))
        batch.execute("""INSERT INTO trip_edits(boundary_key,decision,before_day,after_day,media_ids_json)
            VALUES (?,?,?,?,?)""", (key, decision, before, after, photos))
        done = pipeline.refresh_trips(batch)
        if decision != "clear" and not _pair(batch, key):
            raise StaleBoundary
        return {"action": decision, "rebuilt": list(done), "state": _state(batch),
                "trips": batch.execute("SELECT count(*) FROM trips").fetchone()[0]}


def review(conn, trip=None):
    """One trip's editable edges, or all owner changes including unmatched ones."""
    conn.execute("SAVEPOINT boundary_review")
    try:
        return _review(conn, trip)
    finally:
        conn.execute("RELEASE boundary_review")


def _review(conn, trip):
    from . import trip_names

    state = _state(conn)
    if trip is None:
        changes = [dict(row) for row in conn.execute("""
            SELECT e.boundary_key AS key,e.before_day,e.after_day,e.decision,
                   b.visit_id IS NULL AS detached,json_array_length(e.media_ids_json) AS photos
            FROM current_trip_edits e LEFT JOIN trip_basis b ON e.boundary_key=b.boundary_key
            WHERE e.decision!='clear' ORDER BY e.id DESC""")]
        return {"state": state, "items": changes}
    titles = trip_names.titles(conn)
    selected = [tid for tid, t in titles.items() if t["key"] == trip]
    if len(selected) != 1:
        raise StaleBoundary
    tid = selected[0]
    stops = list(conn.execute("""
        SELECT b.boundary_key,t.trip_id,v.started_at,v.ended_at,v.photo_count,
               v.started_utc,v.ended_utc,e.decision,v.id,v.center_lat,v.center_lon,
               (SELECT min(vm.media_id) FROM visit_media vm WHERE vm.visit_id=v.id) AS cover
        FROM trip_basis b JOIN visits v ON v.id=b.visit_id JOIN trip_visits t ON t.visit_id=v.id
        JOIN trips s ON s.id=t.trip_id AND s.created_by LIKE 'group-%'
        LEFT JOIN current_trip_edits e ON b.boundary_key=e.boundary_key
        ORDER BY b.position"""))
    items = []
    for prior, following in zip(stops, stops[1:]):
        if not following["boundary_key"] or tid not in (prior["trip_id"], following["trip_id"]):
            continue
        active = following["decision"] in ("split", "join")
        same = prior["trip_id"] == following["trip_id"]
        gap = datetime.fromisoformat(following["started_utc"]) - datetime.fromisoformat(prior["ended_utc"])
        items.append({"key": following["boundary_key"], "decision": following["decision"] if active else None,
                      "action": "clear" if active else "split" if same else "join",
                      "before": _stop(prior, "ended_at", titles), "after": _stop(following, "started_at", titles),
                      "separate": not same, "gap_seconds": int(gap.total_seconds())})
    return {"state": state, "items": items, "trip": titles[tid]["name"]}


def _stop(row, field, titles):
    from .geo import locate

    near = locate(row["center_lat"], row["center_lon"]) if row["center_lat"] is not None else None
    return {"visit_id": row["id"], "local": row[field], "photos": row["photo_count"],
            "cover": row["cover"], "near": near["city"] if near and near["distance_m"] <= 15_000 else None,
            "trip": titles[row["trip_id"]]["name"], "named": titles[row["trip_id"]]["source"] == "owner"}
