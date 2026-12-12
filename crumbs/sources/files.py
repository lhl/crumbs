"""Preview one structured export using the same readers as direct imports.

No upload cache. An approval binds the exact file, reader, archive and
source state. Repeat the read and the comparison under the write lock.
"""

from hashlib import sha256
import hmac
import json
from typing import Literal, get_args

from .. import runs


Format = Literal["foursquare", "foursquare-history", "swarm", "wanderings", "google-timeline", "calendar", "tripit", "flighty"]
FORMATS = get_args(Format)
_TABLES = {
    "foursquare": ("checkin_observations", "checked_utc", "UTC"),
    "wanderings": ("location_records", "recorded_at", "UTC"),
    "google-timeline": ("timeline_visits", "starts_at", "source"),
    "calendar": ("itinerary_observations", "starts_at", "calendar"),
    "tripit": ("itinerary_observations", "starts_at", "calendar"),
    "flighty": ("flight_observations", "departure_day", "departure"),
}


class StalePreview(ValueError):
    """A different file, format, archive or revision requires a new preview."""


def _read(conn, source: Format, data):
    from .. import flighty, foursquare, itinerary, locations

    if source in ("foursquare", "foursquare-history"):
        return foursquare.import_bytes(conn, data, historical=source == "foursquare-history")
    if source == "swarm":
        from .. import swarm

        if data.startswith(b"PK"):
            raise ValueError("Use one uncompressed check-in JSON part or import the ZIP locally with import-swarm")
        return swarm.import_download(conn, data)
    if source == "wanderings":
        stats = locations.import_bytes(conn, data)
        return {"points": stats["points_in_file"], "new": stats["new_points"]}
    if source == "google-timeline":
        from .. import google_timeline

        return google_timeline.import_bytes(conn, data)
    if source == "flighty":
        return flighty.import_bytes(conn, data)
    return itinerary.import_bytes(conn, data, tripit=source == "tripit")


def import_file(conn, source: Format, data: bytes, confirm: str | None = None):
    """Return aggregate counts for the input and the range of newly written observations."""
    if source not in FORMATS or not data:
        raise ValueError("Choose a supported source and a nonempty file.")
    if conn.in_transaction:
        raise ValueError("Finish the current transaction first.")
    kind = "foursquare" if source in ("foursquare-history", "swarm") else source
    table, clock, basis = _TABLES[kind]
    digest = sha256(data).hexdigest()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
        # Restored working copies inherit the archive key for durable evidence
        # links. A preview, like a removal approval, is local to one copy.
        path = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
        prior = conn.execute(f"SELECT coalesce(max(id),0) FROM {table}").fetchone()[0]
        # A withdrawal need not affect the highest surviving row ID.
        batches = [r[0] for r in conn.execute("SELECT id FROM source_imports WHERE kind=? ORDER BY id", (kind,))]
        stats = _read(runs.Batch(conn), source, data)
        count, first, last, dated = conn.execute(f"""
            SELECT count(*), min(d), max(d), count(d)
            FROM (SELECT date(substr({clock},1,10)) d FROM {table} WHERE id>?)""", (prior,)).fetchone()
        result = {"source": source, "bytes": len(data), "stats": stats, "writes": count,
                  "first_day": first, "last_day": last, "undated": count - dated, "basis": basis}
        signed = json.dumps([path, digest, batches, prior, result], sort_keys=True).encode()
        code = hmac.digest(secret, b"structured-import:" + signed, "sha256").hex()
        if confirm is None:
            conn.rollback()
            return {**result, "state": "preview", "confirm": code if count else None}
        if not count or not confirm.isascii() or not hmac.compare_digest(confirm, code):
            raise StalePreview("The file, source or archive changed. Preview the import again.")
        return {**result, "state": "saved"}
