"""Owner-only explanations for observations set aside from photo matches.

The full graph determines ambiguity even if a filter hides competing
venues. Never turn proximity, a short time gap or a repeat into a link.
"""

from collections import defaultdict
from datetime import timedelta
import hmac
import json

from . import checkins, corrections
from .timeutil import utc_naive


def _edge(item):
    return {key: item[key] for key in ("distance_m", "gap_s", "phase")}


class Overlaps:
    REASONS = ("venues", "stops", "both", "repeat", "competing", "rejected", "confirmed", "pending")

    def __init__(self, conn, *, around_visit=None):
        self.conn = conn
        self.unique, self.by_visit = checkins.matches(conn, around_visit=around_visit)
        self.by_id = defaultdict(list)
        self.venues = {}
        for vid, rows in self.by_visit.items():
            self.venues[vid] = len({(r["provider"], r["venue_id"]) for r in rows})
            for r in rows:
                self.by_id[r["id"]].append((vid, r))
        self.rejected = {tuple(row) for row in conn.execute("""
            SELECT q.visit_id,c.id FROM rejected_checkin_links q
            JOIN checkins c ON c.provider=q.provider AND c.external_id=q.external_id""")}
        self.claimed_visits = set()
        self.claimed_checkins = set()
        for vid, provider, key in conn.execute("""
                SELECT u.visit_id,c.provider,c.external_id FROM confirmed_checkin_links u
                JOIN checkin_observations c ON c.id=u.checkin_id"""):
            self.claimed_visits.add(vid)
            self.claimed_checkins.add((provider, key))

    def reserved(self, vid, row):
        return vid in self.claimed_visits or (row["provider"], row["external_id"]) in self.claimed_checkins

    def reason(self, cid):
        candidates = self.by_id[cid]
        if all((vid, cid) in self.rejected for vid, _ in candidates):
            return "rejected"
        if all(self.reserved(vid, row) for vid, row in candidates):
            return "confirmed"
        venues = any(self.venues[vid] > 1 for vid, _ in candidates)
        if len(candidates) > 1:
            return "both" if venues else "stops"
        if venues:
            return "venues"
        vid = candidates[0][0]
        if vid not in self.unique:
            # A different check-in at the same venue has multiple possible stops.
            return "competing"
        return "pending" if self.unique[vid]["id"] == cid else "repeat"

    def for_checkin(self, cid):
        """List the matching stops in camera time without disclosing coordinates."""
        rows = sorted(self.by_id[cid], key=lambda pair: (pair[1]["gap_s"], pair[1]["distance_m"], pair[0]))
        stops = []
        for vid, item in rows[:10]:
            visit = self.conn.execute("SELECT started_at,ended_at,photo_count FROM visits WHERE id=?", (vid,)).fetchone()
            stops.append({"visit_id": vid, **dict(visit), **_edge(item), "venues": self.venues[vid],
                          "rejected": (vid, cid) in self.rejected, "reserved": self.reserved(vid, item)})
        return {"reason": self.reason(cid), "total": len(rows), "stops": stops}


def for_visit(conn, vid, *, question_id=None):
    """Other check-ins near this stop, including declined associations."""
    overlaps = Overlaps(conn, around_visit=vid)
    items = []
    linked = checkins.evidence(conn, vid)
    for row in overlaps.by_visit.get(vid, ()):
        cid = row["id"]
        if linked and cid == linked["id"]:
            continue
        stamp, offset = row["checked_utc"], row["offset_min"]
        if offset is not None:
            try:
                local = utc_naive(stamp) + timedelta(minutes=offset)
                stamp = local.replace(tzinfo=None).isoformat(" ")
            except OverflowError:
                offset = None
        reason = overlaps.reason(cid)
        if (vid, cid) in overlaps.rejected:
            reason = "rejected"
        elif overlaps.reserved(vid, row):
            reason = "confirmed"
        items.append({"id": cid, "name": row["venue_name"], "category": row["category"],
                      "time": stamp, "offset_min": offset, **_edge(row),
                      "stops": len(overlaps.by_id[cid]), "reason": reason})
    items.sort(key=lambda item: (item["gap_s"], item["distance_m"], item["id"]))
    if items and question_id and not linked:
        _choices(conn, vid, question_id, overlaps, items)
    return items


def _choices(conn, vid, question_id, overlaps, items):
    """Sign the observations and competing options shown for this question.

    The caller reads an open question or has just claimed it for a write.
    A single automatic link uses the usual yes/no review.
    """
    q = conn.execute("""SELECT id,visit_id,kind,subject,place_id,media_id FROM review_questions
                        WHERE id=? AND visit_id=? AND kind!='checkin'""", (question_id, vid)).fetchone()
    photos = corrections.visit_media_ids(conn, vid)
    if not q or not photos:
        return
    visit = conn.execute("""SELECT started_utc,ended_utc,started_at,ended_at,center_lat,center_lon
                            FROM visits WHERE id=?""", (vid,)).fetchone()
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    # Observation IDs are immutable. Bind the alternative stop IDs too,
    # even when a regroup leaves the same number of possible stops.
    competing = [sorted(v for v, _ in overlaps.by_id[r["id"]]) for r in items]
    payload = json.dumps([list(q), list(visit), photos, items, competing], separators=(",", ":"))
    base = hmac.new(secret, b"review-checkin:" + payload.encode(), "sha256")
    assigned = {r[0] for r in conn.execute(
        "SELECT checkin_id FROM current_visit_checkins WHERE checkin_id IN (SELECT value FROM json_each(?))",
        (json.dumps([item["id"] for item in items]),))}
    for item in items:
        if item["reason"] not in ("venues", "stops", "both", "competing"):
            continue
        if item["id"] in assigned:
            continue
        signature = base.copy()
        signature.update(str(item["id"]).encode())
        item["choice"] = signature.hexdigest()


def selected(conn, vid, question_id, choice):
    """Recheck the full set after the caller acquires the answer write lock."""
    if not isinstance(choice, str) or len(choice) != 64 or not choice.isascii():
        return None
    return next((item for item in for_visit(conn, vid, question_id=question_id)
                 if hmac.compare_digest(item.get("choice", ""), choice)), None)
