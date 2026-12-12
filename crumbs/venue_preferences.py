"""Private, explicit owner choices tied to a single Foursquare venue identity."""
import hmac
import json


class StalePreference(Exception):
    """The evidence, current venue or latest decision changed since display."""


def _venue_key(secret, venue_id):
    return hmac.digest(secret, b"foursquare-venue:" + venue_id.encode(), "sha256")


def _form(secret, path, row, previous, inactive):
    # Sign the exact source observation, not just a local ID that can be reused.
    basis = [path, row["id"], row["external_id"], row["venue_id"], row["venue_name"],
             row["checked_utc"], previous["id"] if previous else 0, inactive]
    payload = json.dumps(basis, separators=(",", ":")).encode()
    key = hmac.digest(secret, b"venue-preference:" + payload, "sha256").hex()
    return {"key": key, "saved": bool(previous and previous["saved"]), "liked": bool(previous and previous["liked"])}


def _archive(conn):
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    path = next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")
    return secret, path


def selected(conn, preference):
    if preference not in ("saved", "liked"):
        raise ValueError("Invalid venue preference")
    return {r["venue_id"] for r in conn.execute("""
        SELECT p.saved,p.liked,o.venue_id FROM current_venue_preferences p
        JOIN checkin_observations o ON o.id=p.observation_id WHERE p.saved OR p.liked""") if r[preference]}


def attach(conn, items):
    """Add write keys only to owner History, never to Ask or its model context."""
    if not items:
        return
    secret, path = _archive(conn)
    marks = {r["venue_key"]: r for r in conn.execute("SELECT * FROM current_venue_preferences")}
    ids = [item["id"] for item in items]
    rows = {r["id"]: r for r in conn.execute(
        "SELECT * FROM checkin_observations WHERE id IN (" + ",".join("?" for _ in ids) + ")", ids)}
    for item in items:
        r = rows[item["id"]]
        if r["venue_id"]:
            previous = marks.get(_venue_key(secret, r["venue_id"]))
            item["preference"] = _form(secret, path, r, previous, False)


def inactive(conn, offset, limit):
    """If a sync has reassigned all records, keep the old choice clearable."""
    secret, path = _archive(conn)
    rows = conn.execute("""SELECT p.id AS revision,p.saved,p.liked,o.*
        FROM current_venue_preferences p JOIN checkin_observations o ON o.id=p.observation_id
        WHERE (p.saved OR p.liked) AND o.venue_id NOT IN (
            SELECT venue_id FROM checkins WHERE provider='foursquare' AND venue_id IS NOT NULL)
        ORDER BY p.id DESC""")
    items = []
    total = 0
    for r in rows:
        if offset <= total < offset + limit:
            previous = {"id": r["revision"], "saved": r["saved"], "liked": r["liked"]}
            items.append({"id": r["id"], "name": r["venue_name"], "category": r["category"],
                          "preference": _form(secret, path, r, previous, True)})
        total += 1
    return total, items


def change(conn, checkin_id, key, saved, liked):
    if type(saved) is not bool or type(liked) is not bool:
        raise ValueError("Use boolean venue preferences")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        r = conn.execute("SELECT * FROM checkin_observations WHERE provider='foursquare' AND id=?",
                         (checkin_id,)).fetchone()
        if not r or not r["venue_id"]:
            raise StalePreference
        secret, path = _archive(conn)
        venue = _venue_key(secret, r["venue_id"])
        previous = conn.execute("SELECT * FROM current_venue_preferences WHERE venue_key=?", (venue,)).fetchone()
        detached = not conn.execute("SELECT 1 FROM checkins WHERE id=?", (checkin_id,)).fetchone()
        if detached:
            # Clearing requires the original selection and no current check-in at this venue.
            if saved or liked or not previous or previous["observation_id"] != checkin_id or conn.execute(
                    "SELECT 1 FROM checkins WHERE provider='foursquare' AND venue_id=?", (r["venue_id"],)).fetchone():
                raise StalePreference
        form = _form(secret, path, r, previous, detached)
        if not hmac.compare_digest(form["key"], key) or (saved, liked) == (form["saved"], form["liked"]):
            raise StalePreference
        conn.execute("INSERT INTO venue_preferences(venue_key,observation_id,saved,liked) VALUES(?,?,?,?)",
                     (venue, checkin_id, saved, liked))
    return {"saved": saved, "liked": liked}
