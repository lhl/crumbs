"""Owner-only explanations for observations set aside from photo matches.

The full graph determines ambiguity even if a filter hides competing
venues. Never turn proximity, a short time gap or a repeat into a link.
"""

from collections import defaultdict
from datetime import timedelta

from . import checkins
from .timeutil import utc_naive


def _edge(item):
    return {key: item[key] for key in ("distance_m", "gap_s", "phase")}


class Overlaps:
    REASONS = ("venues", "stops", "both", "repeat", "competing", "rejected", "pending")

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
            SELECT visit_id,json_extract(answer,'$.rejected_checkin') FROM review_questions
            WHERE json_extract(answer,'$.rejected_checkin') IS NOT NULL""")}

    def reason(self, cid):
        candidates = self.by_id[cid]
        if all((vid, cid) in self.rejected for vid, _ in candidates):
            return "rejected"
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
                          "rejected": (vid, cid) in self.rejected})
        return {"reason": self.reason(cid), "total": len(rows), "stops": stops}


def for_visit(conn, vid):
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
        items.append({"id": cid, "name": row["venue_name"], "category": row["category"],
                      "time": stamp, "offset_min": offset, **_edge(row),
                      "stops": len(overlaps.by_id[cid]),
                      "reason": "rejected" if (vid, cid) in overlaps.rejected else overlaps.reason(cid)})
    return sorted(items, key=lambda item: (item["gap_s"], item["distance_m"], item["id"]))
