"""An owner's offline directory search scoped to one open review.

A query is just a filter. Only the exact listing at the stop can be
selected. Changing a name, position, sector, question or set of photos
invalidates the choice. Search never inserts a ranking candidate.
"""

import hmac
import json

from . import corrections, directory, names


def _encode(data):
    return json.dumps(data, separators=(",", ":")).encode()


def _options(conn, question, sector=None):
    vid = question["visit_id"]
    photos = corrections.visit_media_ids(conn, vid)
    visit = conn.execute(
        "SELECT started_at,ended_at,center_lat,center_lon FROM visits WHERE id=?", (vid,)).fetchone()
    if not photos or not visit:
        raise LookupError("Stop changed. Refresh review.")
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    scope = [question[k] for k in ("id", "visit_id", "kind", "subject", "place_id", "checkin_id", "media_id")]
    signature = hmac.new(secret, b"review-directory:" + _encode([scope, list(visit), photos]), "sha256")
    located = visit["center_lat"] is not None and visit["center_lon"] is not None
    rows = directory.nearby(conn, visit["center_lat"], visit["center_lon"], sector)
    return located, rows, signature


def _item(row, signature, top):
    item = {k: row[k] for k in ("id", "name", "source", "kind", "sector", "distance_m")}
    if row["id"] != top:
        signed = signature.copy()
        signed.update(_encode([item, row["external_id"], row["lat"], row["lon"], row["names_json"]]))
        item["choice"] = signed.hexdigest()
    return item


def page(conn, question_id, *, q="", sector=None, offset=0):
    term = names.normalize(q)
    if (q.strip() and not term) or len(q) > 120 or not 0 <= offset < 2**63:
        raise ValueError("Invalid directory filter")
    conn.execute("SAVEPOINT review_directory")
    try:
        question = conn.execute("SELECT * FROM review_questions WHERE id=? AND status='open'",
                                (question_id,)).fetchone()
        if not question:
            raise LookupError("Question unavailable. Refresh review.")
        located, rows, signature = _options(conn, question, sector)
        matches = []
        for row in rows:
            match = None
            if term:
                match = next((n for n in names.place_names(row) if term in names.normalize(n)), None)
                if not match:
                    continue
            matches.append((row, match))
        size = directory.PAGE
        items = []
        for row, match in matches[offset:offset + size]:
            item = _item(row, signature, question["place_id"])
            if match and match != row["name"]:
                item["alias"] = match
            items.append(item)
        return {"located": located, "radius_m": directory.RADIUS_M, "items": items,
                "total": len(matches), "offset": offset, "previous": max(0, offset - size) if offset else None,
                "next": offset + size if offset + size < len(matches) else None}
    finally:
        conn.execute("RELEASE review_directory")


def selected(conn, question, choice):
    """Recheck in the transaction that claimed the question for this answer."""
    if not isinstance(choice, str) or len(choice) != 64 or not choice.isascii():
        return None
    try:
        _, rows, signature = _options(conn, question)
    except LookupError:
        return None
    for row in rows:
        item = _item(row, signature, question["place_id"])
        if hmac.compare_digest(item.get("choice", ""), choice):
            return item
    return None
