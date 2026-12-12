"""Owner-only stops supported by check-ins outside the photo matches.

Keep these groups separate from photo visits. They must never become
inputs to the time/distance benchmark used to determine eligibility.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import timedelta

from . import checkins
from .places import haversine_m
from .timeutil import utc_naive

SPAN_MIN = 60


def _support(conn, rows):
    """Dwell centers are corroboration only, never an inferred duration."""
    by_id = defaultdict(list)
    # Reuse the sorted check-ins. A join can scan the entire latest-version
    # view per dwell. Each index below is a UTC instant in ascending order.
    times = [r["checked_utc"] for r in reversed(rows)]
    for start, end, y, x in conn.execute("""
            SELECT started_at,ended_at,center_lat,center_lon FROM stays
            WHERE started_at IS NOT NULL AND ended_at IS NOT NULL
              AND center_lat IS NOT NULL AND center_lon IS NOT NULL"""):
        for i in range(bisect_left(times, start), bisect_right(times, end)):
            item = rows[-1 - i]
            if item["lat"] is None or item["lon"] is None:
                continue
            distance = haversine_m(item["lat"], item["lon"], y, x)
            if distance <= checkins.RADIUS_M:
                by_id[item["id"]].append(round(distance, 1))
    return by_id


def _together(first, current, photos):
    if (first["venue_id"] != current["venue_id"] or first["offset_min"] is None
            or first["offset_min"] != current["offset_min"] or not first["displayed"] or not current["displayed"]
            or first["displayed"][:10] != current["displayed"][:10]):
        return False
    start, end = first["checked_utc"], current["checked_utc"]
    return (utc_naive(end) - utc_naive(start) <= timedelta(minutes=SPAN_MIN)
            and bisect_right(photos, start) == bisect_right(photos, end)
            and haversine_m(first["lat"], first["lon"], current["lat"], current["lon"]) <= checkins.RADIUS_M)


def _partition(conn, rows, counts, selected, overlaps):
    # rows are newest first. Anchor to the earliest observation, so a later
    # check-in cannot move the beginning of an earlier group.
    photos = [r[0] for r in conn.execute(
        "SELECT started_utc FROM visits WHERE started_utc IS NOT NULL ORDER BY started_utc")]
    group = []
    for row in reversed(rows):
        if row["visit_id"] is not None:
            skip = "linked"
        elif row["id"] in overlaps.by_id:
            # Includes ambiguous, rejected and not-yet-rebuilt associations.
            skip = "near_photo_stop"
            if row["id"] in selected:
                counts["overlap_reasons"][overlaps.reason(row["id"])] += 1
        elif not row["venue_id"] or not row["venue_name"] or row["lat"] is None or row["lon"] is None:
            skip = "incomplete_venue"
        else:
            skip = None
        if group and (skip or not _together(group[0], row, photos)):
            yield group
            group = []
        if skip:
            counts[skip] += row["id"] in selected
        else:
            group.append(row)
    if group:
        yield group


def page(conn, rows, selected, offset, limit, overlaps, *, first=False, support=""):
    """Group the entire sequence before filtering. Never join across hidden records."""
    dwells = _support(conn, rows)
    counts = {"matching_checkins": len(selected), "linked": 0, "near_photo_stop": 0, "incomplete_venue": 0,
              "included": 0, "stops": 0, "repeated": 0, "with_dwell": 0, "checkins_with_dwell": 0,
              "max_span_min": SPAN_MIN, "radius_m": checkins.RADIUS_M, "photo_window_min": checkins.WINDOW_MIN,
              "overlap_reasons": dict.fromkeys(overlaps.REASONS, 0)}
    groups = []
    for group in _partition(conn, rows, counts, selected, overlaps):
        members = [r for r in group if r["id"] in selected]
        if not members:
            continue
        supported = sum(r["id"] in dwells for r in members)
        counts["included"] += len(members)
        counts["stops"] += 1
        counts["repeated"] += len(members) > 1
        counts["with_dwell"] += supported > 0
        counts["checkins_with_dwell"] += supported
        if (support == "gps" and not supported) or (support == "repeated" and len(members) < 2):
            continue
        groups.append(members)

    if not first:
        groups.reverse()
    items = []
    for members in groups[offset:offset + limit]:
        observations = []
        for r in members:
            distances = dwells.get(r["id"], [])
            observations.append({"id": r["id"], "name": r["venue_name"], "category": r["category"],
                                 "time": r["displayed"] or r["checked_utc"],
                                 "offset_min": r["offset_min"] if r["displayed"] else None,
                                 "earlier_names": selected[r["id"]], "dwells": len(distances),
                                 "nearest_dwell_m": min(distances, default=None)})
        items.append((members[-1], observations))
    return counts, len(groups), items


def answer(out, params, report, first, last):
    """Cite all observations in the shown groups, including the supporting instants."""
    count = report["total"]
    if not count:
        return {**out, "answer": "No matching check-in stops outside the photo matches."}
    groups = report["items"][:1 if first or last else 6]
    title = f"{count:,} possible check-in stop{'s' if count != 1 else ''} without a photo match"
    if params.get("support") == "gps":
        title += " · nearby GPS dwell"
    elif params.get("support") == "repeated":
        title += " · multiple check-ins"
    if params.get("area"):
        title += " · approximate area"
    if params.get("photos"):
        title += " · " + checkins.PHOTO_FILTERS[params["photos"]]
    if first or last or count > len(groups):
        title += " · " + ("earliest" if first else "latest" if last else "newest six")
    lines = [title, "Recorded check-in times only. Visit duration is unknown."]
    for group in groups:
        lines.append("- " + group["name"])
        for item in group["observations"]:
            out["evidence"]["checkins"].append(item["id"])
            text = checkins.display_time(item, seconds=True)
            if item["name"] != group["name"]:
                text += " · " + item["name"]
            if names := item["earlier_names"]:
                text += " · earlier record " + ", ".join(row["name"] for row in names)
            if item["dwells"]:
                text += f" · nearest GPS dwell center {item['nearest_dwell_m']:g} m away"
            lines.append("  " + text)
    return {**out, "status": "answered", "answer": "\n".join(lines),
            "checkin_stops": groups, "checkin_filters": params}
