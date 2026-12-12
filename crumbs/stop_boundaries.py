"""Owner boundaries between consecutive photos in the inferred stop sequence.

A boundary key covers both complete inferred groups, including clocks and GPS.
Other decisions on those same groups never change the key. Revised evidence
detaches the decision until its original basis returns or the owner clears it.
"""

from dataclasses import dataclass
from datetime import datetime
import hmac
import json

from . import geo


@dataclass
class Span:
    members: list
    edited: bool


def _key(secret, value):
    payload = json.dumps(value, separators=(",", ":")).encode()
    return hmac.digest(secret, b"stop-boundary:" + payload, "sha256").hex()


def _spans(photos):
    """Reconstruct a contiguous range of complete output stops from the basis."""
    parts = []
    previous = first = None
    size = 0
    current = []
    for row, group, count, decision in photos:
        if current and (decision == "split" or (group != previous and decision != "join")):
            parts.append(Span(current, first != previous or len(current) != size))
            current = []
        if not current:
            first, size = group, count
        current.append(row)
        previous = group
    if current:
        parts.append(Span(current, first != previous or len(current) != size))
    return parts


def project(conn, inferred):
    """Publish camera order and apply exact owner edits in the grouping transaction."""
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    edits = dict(conn.execute("SELECT boundary_key,decision FROM current_stop_edits WHERE decision!='clear'"))
    basis = []

    def photos():
        previous = None
        for group in inferred:
            source = _key(secret, [[r["id"], r["local"], r["utc"], r["gps_lat"], r["gps_lon"]] for r in group])
            for i, row in enumerate(group):
                boundary = _key(secret, [previous, source, i]) if previous else None
                basis.append((row["id"], len(basis), source, len(group), boundary))
                yield row, source, len(group), edits.get(boundary)
                previous = source

    result = _spans(photos())
    conn.executemany("""INSERT INTO stop_basis(media_id,position,group_key,group_size,boundary_key)
        VALUES (?,?,?,?,?)""", basis)
    return result


def regroup(conn, visit_ids):
    """Reapply decisions to the one or two contiguous stops touching an edit."""
    rows = list(conn.execute("""
        SELECT b.media_id AS id,t.local,t.utc,m.gps_lat,m.gps_lon,b.group_key,b.group_size,
               b.position,e.decision
        FROM visit_media vm JOIN stop_basis b USING(media_id) JOIN current_media_time t USING(media_id)
        JOIN media_items m ON m.id=b.media_id LEFT JOIN current_stop_edits e USING(boundary_key)
        WHERE vm.visit_id IN (SELECT value FROM json_each(?)) ORDER BY b.position""",
        (json.dumps(visit_ids),)))
    count, total = conn.execute("""SELECT count(*),sum(photo_count) FROM visits WHERE
        created_by LIKE 'group-%' AND id IN (SELECT value FROM json_each(?))""", (json.dumps(visit_ids),)).fetchone()
    if (not rows or count != len(visit_ids) or total != len(rows)
            or rows[-1]["position"] - rows[0]["position"] + 1 != total):
        raise StaleBoundary
    return _spans((r, r["group_key"], r["group_size"], r["decision"]) for r in rows)


class StaleBoundary(Exception):
    """An outdated stop, changed evidence, or an invalid operation."""


def _state(conn):
    from . import pipeline

    # A place answer can leave reconcile pending. The edit refreshes it too.
    if set(pipeline.stale_stages(conn)) - {"reconcile"}:
        raise StaleBoundary
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    return _key(secret, list(map(tuple, conn.execute("SELECT * FROM revisions ORDER BY dataset"))))


def identity(conn, visit_id):
    """Tie History to the current set of photos, including when IDs get reused."""
    ids = [r[0] for r in conn.execute("""
        SELECT b.media_id FROM visit_media m JOIN stop_basis b USING(media_id)
        JOIN visits v ON v.id=m.visit_id WHERE m.visit_id=? AND v.created_by LIKE 'group-%'
        ORDER BY b.position""", (visit_id,))]
    if not ids:
        return None
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    return _key(secret, ["visit", visit_id, ids])


def _photo(row):
    return {"id": row["media_id"], "local": row["local"], "visit_id": row["visit_id"],
            "count": row["photo_count"], "answered": bool(row["answered"])}


def _pair_info(left, right):
    active = right["decision"] in ("split", "join")
    separate = left["visit_id"] != right["visit_id"]
    gap = datetime.fromisoformat(right["utc"]) - datetime.fromisoformat(left["utc"])
    distance = None
    if left["gps_lat"] is not None and right["gps_lat"] is not None:
        distance = round(geo.haversine_m(left["gps_lat"], left["gps_lon"], right["gps_lat"], right["gps_lon"]))
    return {"key": right["boundary_key"], "decision": right["decision"] if active else None,
            "action": "clear" if active else "join" if separate else "split",
            "before": _photo(left), "after": _photo(right), "separate": separate,
            "gap_seconds": int(gap.total_seconds()), "distance_m": distance}


def review(conn, visit=None):
    """Read one stop's internal and adjacent boundaries or list all active edits."""
    conn.execute("SAVEPOINT stop_review")
    try:
        state = _state(conn)
        if visit is None:
            changes = [dict(r) for r in conn.execute("""
                SELECT e.boundary_key AS key,e.before_local,e.after_local,e.decision,
                       b.media_id IS NULL AS detached,json_array_length(e.media_ids_json) AS photos
                FROM current_stop_edits e LEFT JOIN stop_basis b USING(boundary_key)
                WHERE e.decision!='clear' ORDER BY e.id DESC""")]
            return {"state": state, "items": changes}
        key = identity(conn, visit)
        if not key:
            raise StaleBoundary
        first, last = conn.execute("""SELECT min(b.position),max(b.position)
            FROM visit_media m JOIN stop_basis b USING(media_id) WHERE m.visit_id=?""", (visit,)).fetchone()
        rows = list(conn.execute("""
            SELECT b.position,b.media_id,b.boundary_key,t.local,t.utc,m.gps_lat,m.gps_lon,
                   v.id AS visit_id,v.photo_count,e.decision,
                   EXISTS(SELECT 1 FROM review_questions q WHERE q.visit_id=v.id AND q.status!='open') AS answered
            FROM stop_basis b JOIN media_items m ON m.id=b.media_id JOIN current_media_time t USING(media_id)
            JOIN visit_media vm USING(media_id) JOIN visits v ON v.id=vm.visit_id
            LEFT JOIN current_stop_edits e USING(boundary_key)
            WHERE b.position BETWEEN ? AND ? AND v.created_by LIKE 'group-%' ORDER BY b.position""",
            (first-1, last+1)))
        if any(r["visit_id"] != visit for r in rows if first <= r["position"] <= last):
            raise StaleBoundary
        items = [_pair_info(a, b) for a, b in zip(rows, rows[1:]) if b["position"] == a["position"] + 1]
        return {"state": state, "stop_key": key, "items": items}
    finally:
        conn.execute("RELEASE stop_review")


def _edge(conn, key):
    return conn.execute("""
        SELECT l.group_key,r.group_key,a.local,b.local,lv.visit_id,rv.visit_id
        FROM stop_basis r JOIN stop_basis l ON l.position=r.position-1
        JOIN current_media_time a ON a.media_id=l.media_id JOIN current_media_time b ON b.media_id=r.media_id
        JOIN visit_media lv ON lv.media_id=l.media_id JOIN visit_media rv ON rv.media_id=r.media_id
        WHERE r.boundary_key=?""", (key,)).fetchone()


def change(conn, key, state, decision):
    """Append one decision and publish all affected stages in one transaction."""
    from . import pipeline, runs

    if decision not in ("split", "join", "clear"):
        raise ValueError("Invalid stop edit.")
    with runs.atomic(conn) as batch:
        if state != _state(batch):
            raise StaleBoundary
        prior = batch.execute("""SELECT before_local,after_local,media_ids_json FROM current_stop_edits
            WHERE boundary_key=? AND decision!='clear'""", (key,)).fetchone()
        edge = _edge(batch, key)
        if decision == "clear":
            if not prior:
                raise StaleBoundary
            before, after, photos = prior
        else:
            if prior or not edge or (edge[0] == edge[1]) != (decision == "split"):
                raise StaleBoundary
            left, right, before, after, _, _ = edge
            ids = [r[0] for r in batch.execute("""SELECT media_id FROM stop_basis
                WHERE group_key IN (?,?) ORDER BY media_id""", (left, right))]
            photos = json.dumps(ids, separators=(",", ":"))
        batch.execute("""INSERT INTO stop_edits(boundary_key,decision,before_local,after_local,media_ids_json)
            VALUES (?,?,?,?,?)""", (key, decision, before, after, photos))
        affected = sorted(set(edge[4:])) if edge else []
        done = pipeline.refresh_stop_edit(batch, affected)
        final = _edge(batch, key)
        if (edge and (not final or (edge[4] == edge[5]) == (final[4] == final[5]))) or (not edge and final):
            raise StaleBoundary
        return {"action": decision, "rebuilt": list(done), "state": _state(batch),
                "stops": batch.execute("SELECT count(*) FROM visits").fetchone()[0],
                "before": final[4] if final else None, "after": final[5] if final else None}
