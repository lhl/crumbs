"""Compare camera stops to check-ins without training on the answers.

A time and distance overlap is evidence for a link. It is never an owner
confirmation. Exclude both kinds of ambiguity from benchmark denominators.
"""

from collections import Counter, defaultdict
from datetime import timedelta
import re

from . import areas, place_links, venue_preferences
from .names import normalize, place_names
from .places import haversine_m
from .timeutil import utc_naive

WINDOW_MIN = 30
RADIUS_M = 150
IDENTITY_M = 100


def matches(conn, *, around_visit=None):
    """Return plausible associations and counts, independent of model guesses.

    A detail read can limit the search to a visit and the stops that
    could compete for its check-ins. Only that visit's result is complete.
    """
    window = timedelta(minutes=WINDOW_MIN)
    by_visit = defaultdict(list)
    by_checkin = Counter()
    sql = """SELECT id,started_utc,ended_utc,center_lat,center_lon FROM visits
             WHERE started_utc IS NOT NULL AND ended_utc IS NOT NULL AND center_lat IS NOT NULL
             AND center_lon IS NOT NULL"""
    params = []
    if around_visit is not None:
        target = conn.execute(sql + " AND id=?", (around_visit,)).fetchone()
        if not target:
            return {}, {}
        # Each stop has its own margin on both sides of the check-in.
        sql += " AND started_utc<=? AND ended_utc>=?"
        params = [t.replace(tzinfo=None).isoformat(" ") for t in (
            utc_naive(target["ended_utc"]) + 2 * window, utc_naive(target["started_utc"]) - 2 * window)]
    for v in conn.execute(sql, params):
        start, end = utc_naive(v["started_utc"]), utc_naive(v["ended_utc"])
        limits = [(t.replace(tzinfo=None)).isoformat(" ") for t in (start - window, end + window)]
        for r in conn.execute(
                "SELECT * FROM checkins WHERE checked_utc BETWEEN ? AND ? AND lat IS NOT NULL "
                "AND lon IS NOT NULL AND venue_name IS NOT NULL AND venue_id IS NOT NULL", limits):
            distance = haversine_m(v["center_lat"], v["center_lon"], r["lat"], r["lon"])
            if distance > RADIUS_M:
                continue
            at = utc_naive(r["checked_utc"])
            gap = max(start - at, at - end, timedelta()).total_seconds()
            phase = "before" if at < start else "after" if at > end else "during"
            by_visit[v["id"]].append({**dict(r), "distance_m": round(distance, 1), "gap_s": gap, "phase": phase})
            by_checkin[r["id"]] += 1

    unique = {}
    for vid, rows in by_visit.items():
        venues = {(r["provider"], r["venue_id"]) for r in rows}
        if len(venues) == 1 and all(by_checkin[r["id"]] == 1 for r in rows):
            unique[vid] = min(rows, key=lambda r: (r["gap_s"], r["distance_m"], r["id"]))
    return unique, by_visit


def agrees(place, checkin):
    """Conservative proxy for cross-provider identity, including alternate names."""
    name = normalize(checkin["venue_name"])
    return bool(name and haversine_m(place["lat"], place["lon"], checkin["lat"], checkin["lon"]) <= IDENTITY_M
                and name in {normalize(n) for n in place_names(place)})


def evaluation_cases(conn, unique):
    """Shared references and model guesses for the strict and alternate name reports."""
    food = {r[0] for r in conn.execute(
        """SELECT DISTINCT vm.visit_id FROM visit_media vm JOIN current_classification c
           ON c.media_id=vm.media_id WHERE json_extract(c.labels_json,'$.category')='food'""")}
    for vid, ref in unique.items():
        candidates = conn.execute(
            """SELECT DISTINCT p.id,p.name,p.names_json,p.lat,p.lon FROM visit_place_candidates vc
               JOIN places p ON p.id=vc.place_id WHERE vc.visit_id=? AND vc.evidence IN ('gps','signage-text')""",
            (vid,)).fetchall()
        r = conn.execute("SELECT top_place_id,status FROM visit_resolutions WHERE visit_id=? "
                         "AND created_by LIKE 'reconcile-%' ORDER BY id DESC LIMIT 1", (vid,)).fetchone()
        yield vid, ref, candidates, r, vid in food


def evaluate(conn):
    unique, touched = matches(conn)
    metrics = {"all": Counter(), "food": Counter()}
    overlap = {key: {"with_shared_id": Counter(), "without_shared_id": Counter()} for key in metrics}
    credits = place_links.source_ids(conn)
    for vid, ref, candidates, r, food in evaluation_cases(conn, unique):
        hits = {p["id"] for p in candidates if agrees(p, ref)}
        attributed = credits.get(ref["venue_id"], set()) if ref["provider"] == "foursquare" else set()
        shared = [p for p in candidates if p["id"] in attributed]
        group = "with_shared_id" if shared else "without_shared_id"
        accepted = bool(r and r["status"] in ("candidate-weak", "candidate-strong"))
        strong = bool(r and r["status"] == "candidate-strong")
        hit = bool(r and r["top_place_id"] in hits)
        stats = dict(references=1, with_candidates=bool(candidates), candidate_hits=bool(hits),
                     top_hits=hit, answered=accepted, answer_hits=accepted and hit,
                     strong=strong, strong_hits=strong and hit)
        for key in (["all", "food"] if food else ["all"]):
            metrics[key].update(stats)
            overlap[key][group].update(stats)

    def report(m):
        def ratio(a, b):
            return round(m[a] / m[b], 4) if m[b] else None

        return {"references": m["references"], "with_candidates": m["with_candidates"],
                "candidate_recall": ratio("candidate_hits", "references"),
                "top1_agreement": ratio("top_hits", "references"),
                "abstentions": m["references"] - m["answered"],
                "answered_agreement": ratio("answer_hits", "answered"),
                "strong": m["strong"], "strong_agreement": ratio("strong_hits", "strong")}

    return {"checkins": conn.execute("SELECT count(*) FROM checkins").fetchone()[0],
            "ambiguous_visits": len(touched) - len(unique), "window_min": WINDOW_MIN,
            "radius_m": RADIUS_M, "identity_m": IDENTITY_M,
            "provider_overlap": {key: {group: report(m) for group, m in groups.items()}
                                 for key, groups in overlap.items()},
            **{k: report(v) for k, v in metrics.items()}}


ALGO = "checkin-v1(30min,150m,unique-stop-and-venue)"


def link(conn):
    """Rebuild only inferred links. Check-ins never enter the independent GPS score."""
    unique, touched = matches(conn)
    conn.execute("DELETE FROM visit_checkins")
    for vid, ref in unique.items():
        candidates = conn.execute(
            """SELECT DISTINCT p.id,p.name,p.names_json,p.lat,p.lon FROM visit_place_candidates vc
               JOIN places p ON p.id=vc.place_id WHERE vc.visit_id=?""", (vid,))
        ids = [p["id"] for p in candidates if agrees(p, ref)]
        conn.execute(
            "INSERT INTO visit_checkins(visit_id,checkin_id,place_id,distance_m,gap_s,created_by) "
            "VALUES (?,?,?,?,?,?)", (vid, ref["id"], ids[0] if len(ids) == 1 else None,
                                     ref["distance_m"], ref["gap_s"], ALGO))
    return {"linked": len(unique), "ambiguous_visits": len(touched) - len(unique)}


def evidence(conn, visit_id):
    row = conn.execute(
        """SELECT c.id, c.venue_name AS name, l.place_id, l.distance_m, l.gap_s,
                  p.name AS alternative
           FROM visit_checkins l JOIN checkins c ON c.id=l.checkin_id
           LEFT JOIN visit_resolutions r ON r.visit_id=l.visit_id AND r.created_by LIKE 'reconcile-%'
                AND r.status IN ('candidate-strong', 'candidate-weak')
           LEFT JOIN places p ON p.id=r.top_place_id AND p.id IS NOT l.place_id
           WHERE l.visit_id=? AND NOT EXISTS (
              SELECT 1 FROM review_questions q WHERE q.visit_id=l.visit_id
              AND json_extract(q.answer,'$.rejected_checkin')=c.id)""", (visit_id,)).fetchone()
    return dict(row) if row else None


PAGE_SIZE = 40
DIRECTORY_STATES = {"linked", "suggested", "ambiguous", "conflict", "unlocated"}
PHOTO_FILTERS = {
    "linked": "linked to a photo stop",
    "unlinked": "no photo stop link",
    "overlap": "near a photo stop without a link",
    "same-day": "photos on the date but no stop link",
    "no-photos": "no imported photos on the date",
}


def _directory(conn, venue):
    """Owner detail only. Keep source IDs, raw coordinates and attribution local."""
    if not venue:
        return []
    return [dict(r) for r in conn.execute(
        """SELECT p.name,p.source,l.state,l.basis,round(l.distance_m) AS distance_m,
                  l.names_agree,count(*) OVER () AS total
           FROM current_place_links l JOIN places p ON p.id=l.place_id
           WHERE l.provider='foursquare' AND l.venue_id=?
           ORDER BY l.state='conflict' DESC,l.distance_m,p.id LIMIT 3""", (venue,))]


def _earlier_names(conn):
    """Match only versions of this exact check-in. No aliasing across places or dates."""
    names = defaultdict(list)
    for mid, name, changed in conn.execute(
            """SELECT c.id,h.venue_name,h.venue_id IS NOT c.venue_id
               FROM checkins c JOIN checkin_observations h ON h.provider=c.provider
                 AND h.external_id=c.external_id AND h.id<>c.id
               WHERE c.provider='foursquare' AND h.venue_name IS NOT NULL
                 AND h.venue_name IS NOT c.venue_name
               ORDER BY h.historical,h.id DESC"""):
        prior = {"name": name, "different_id": bool(changed)}
        if prior not in names[mid]:
            names[mid].append(prior)
    return names


def owner_timeline(conn, params):
    return timeline(conn, params, owner=True)


def timeline(conn, params, *, first=False, owner=False):
    conn.execute("SAVEPOINT checkin_read")
    try:
        if owner and params.get("preference") == ["inactive"]:
            if set(params) - {"preference", "offset"} or len(params.get("offset", ["0"])) != 1:
                raise ValueError("Inactive preferences accept only a page offset")
            offset = int(params.get("offset", ["0"])[0])
            if not 0 <= offset < 2**63:
                raise ValueError("Invalid offset")
            total, items = venue_preferences.inactive(conn, offset, PAGE_SIZE)
            return {"items": items, "total": total, "inactive": total, "years": [],
                    "next": offset + PAGE_SIZE if offset + PAGE_SIZE < total else None,
                    "previous": max(0, offset - PAGE_SIZE) if offset else None}
        page = _timeline(conn, params, first)
        if owner:
            venue_preferences.attach(conn, page["items"])
            page["inactive"] = venue_preferences.inactive(conn, 0, 0)[0]
        return page
    finally:
        conn.execute("RELEASE checkin_read")


def _trip_window(conn, key):
    from .trip_names import titles

    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Invalid trip key")
    title = next((t for t in titles(conn).values() if t["key"] == key), None)
    if not title:
        raise LookupError("This trip changed. Reopen Trips to choose its current stops.")
    start, end = conn.execute("SELECT started_utc,ended_utc FROM trips WHERE id=?", (title["trip_id"],)).fetchone()
    if not start or not end or end < start:
        raise LookupError("This trip has no usable UTC interval for check-ins.")
    return title, start, end


def _venue_page(groups, view, offset):
    """Group only matching observations by exact provider identity.

    Input is newest first. The representative ID opens the same observations
    without putting the provider's venue ID on the wire.
    """
    ranked = []
    for records in groups.values():
        row = records[0][0]
        days = {stamp[:10] for _, stamp in records}
        if view == "returns" and len(days) < 2:
            continue
        ranked.append({"id": row["id"], "name": row["venue_name"], "category": row["category"],
                       "count": len(records), "dates": len(days), "first_day": min(days), "last_day": max(days),
                       "utc_fallbacks": sum(r["offset_min"] is None or not r["displayed"] for r, _ in records),
                       "linked": sum(r["visit_id"] is not None for r, _ in records)})
    # Stable ties follow the most recent matching check-in (UTC, then local ID).
    priority = ("dates", "count") if view == "returns" else ("count", "dates")
    ranked.sort(key=lambda r: (-r[priority[0]], -r[priority[1]]))
    return len(ranked), ranked[offset:offset + PAGE_SIZE]


def _timeline(conn, params, first):
    """Bounded owner-only pages, including observations outside the photo timeline.

    Search casefolded text in one pass over the latest observations. Only local
    IDs leave the database. Repeat counts use provider venue identity, never a
    same-name guess about branches.
    """
    from .foursquare import coverage

    filters = ("offset", "year", "q", "venue_at", "area", "month", "directory", "trip", "photos", "view",
               "preference", "support")
    if any(key not in filters or len(values) != 1 for key, values in params.items()):
        raise ValueError("Invalid check-in filter")
    view = params.get("view", ["timeline"])[0]
    if view not in ("timeline", "venues", "returns", "stops"):
        raise ValueError("Invalid check-in view")
    support = params.get("support", [""])[0]
    if "support" in params and (view != "stops" or support not in ("gps", "repeated")):
        raise ValueError("Invalid check-in stop support")
    grouped = view in ("venues", "returns")
    preferred = venue_preferences.selected(conn, params["preference"][0]) if "preference" in params else None
    trip = _trip_window(conn, params["trip"][0]) if "trip" in params else None
    query = params.get("q", [""])[0].strip().casefold()
    year = params.get("year", [""])[0]
    if len(query) > 200 or (year and (not year.isascii() or not year.isdigit() or len(year) != 4)):
        raise ValueError("Expected a four-digit year and at most 200 search characters")
    month = params.get("month", [""])[0]
    if month and not re.fullmatch(r"0[1-9]|1[0-2]", month):
        raise ValueError("Invalid month")
    area = params.get("area", [""])[0].strip()
    if len(area) > 120:
        raise ValueError("Invalid area")
    scope = areas.resolve(conn, area, checkins=True) if area else None
    allowed = scope["checkin_ids"] if scope else set()
    state = params.get("directory", [""])[0]
    if state and state not in DIRECTORY_STATES:
        raise ValueError("Invalid directory filter")
    matches = {r[0] for r in conn.execute(
        "SELECT venue_id FROM current_place_links WHERE provider='foursquare' AND state=?", (state,))} if state else set()
    photos = params.get("photos", [""])[0]
    if photos and photos not in PHOTO_FILTERS:
        raise ValueError("Invalid photo filter")
    overlaps = None
    if photos == "overlap" or view == "stops":
        from .checkin_overlaps import Overlaps

        overlaps = Overlaps(conn)
    photo_days = {r[0] for r in conn.execute(
        "SELECT DISTINCT substr(captured_local,1,10) FROM media_items WHERE captured_local IS NOT NULL"
    )} if photos in ("same-day", "no-photos") else set()
    offset = int(params.get("offset", ["0"])[0])
    if not 0 <= offset < 2**63:
        raise ValueError("Invalid offset")
    venue = None
    if "venue_at" in params:
        key = int(params["venue_at"][0])
        if not 0 < key < 2**63:
            raise ValueError("Invalid check-in ID")
        row = conn.execute("SELECT venue_id FROM checkins WHERE provider='foursquare' AND id=?", (key,)).fetchone()
        if not row or not row[0]:
            raise LookupError("Venue no longer available. Refresh check-ins.")
        venue = row[0]

    earlier = _earlier_names(conn)
    years, venues, page = set(), Counter(), []
    groups = defaultdict(list)
    stop_rows, selected = [], {}
    unidentified = 0
    total = 0
    for r in conn.execute(
            """SELECT c.id,c.venue_id,c.venue_name,c.category,c.offset_min,c.checked_utc,c.lat,c.lon,l.visit_id,
                      datetime(c.checked_utc,printf('%+d minutes',coalesce(c.offset_min,0))) AS displayed
               FROM checkins c LEFT JOIN visit_checkins l ON l.checkin_id=c.id AND NOT EXISTS (
                  SELECT 1 FROM review_questions q WHERE q.visit_id=l.visit_id
                  AND json_extract(q.answer,'$.rejected_checkin')=c.id)
               WHERE c.provider='foursquare' ORDER BY """ +
            ("c.checked_utc,c.id" if first and view == "timeline" else "c.checked_utc DESC,c.id DESC")):
        if view == "stops":
            stop_rows.append(r)
        if r["venue_id"]:
            venues[r["venue_id"]] += 1
        stamp = r["displayed"] or r["checked_utc"]
        years.add(stamp[:4])
        if preferred is not None and r["venue_id"] not in preferred:
            continue
        if trip and not trip[1] <= r["checked_utc"] <= trip[2]:
            continue
        if (venue and r["venue_id"] != venue) or (year and stamp[:4] != year) or (month and stamp[5:7] != month):
            continue
        if area and r["id"] not in allowed:
            continue
        if state and r["venue_id"] not in matches:
            continue
        if photos == "linked" and r["visit_id"] is None:
            continue
        if photos == "overlap" and (r["visit_id"] is not None or not overlaps or r["id"] not in overlaps.by_id):
            continue
        if photos in ("unlinked", "same-day") and r["visit_id"] is not None:
            continue
        if photos == "same-day" and stamp[:10] not in photo_days:
            continue
        if photos == "no-photos" and stamp[:10] in photo_days:
            continue
        old = earlier.get(r["id"], [])
        if query and not any(query in (field or "").casefold() for field in (r["venue_name"], r["category"], stamp)):
            old = [v for v in old if query in v["name"].casefold()]
            if not old:
                continue
        if view == "stops":
            selected[r["id"]] = old[:3]
        elif grouped:
            if r["venue_id"]:
                groups[r["venue_id"]].append((r, stamp))
            else:
                unidentified += 1
        elif offset <= total < offset + PAGE_SIZE:
            page.append((r, old[:3]))
        total += 1

    extra = {}
    evidence = {}
    if view == "stops":
        from . import checkin_stops

        counts, total, spans = checkin_stops.page(conn, stop_rows, selected, offset, PAGE_SIZE, overlaps, first=first,
                                                 support=support)
        page = [(row, selected[row["id"]]) for row, _ in spans]
        evidence = {row["id"]: records for row, records in spans}
        extra = {"view": view, "stop_counts": counts}
    results = []
    for r, old in page:
        results.append({"id": r["id"], "name": r["venue_name"], "category": r["category"],
                        "time": r["displayed"] or r["checked_utc"],
                        "offset_min": r["offset_min"] if r["displayed"] else None,
                        "at_venue": venues.get(r["venue_id"]), "visit_id": r["visit_id"],
                        "directory": _directory(conn, r["venue_id"]), "earlier_names": old})
        if evidence:
            results[-1]["observations"] = evidence[r["id"]]
        if photos == "overlap" and overlaps and not grouped:
            results[-1]["overlap"] = overlaps.for_checkin(r["id"])
    if grouped:
        extra = {"view": view, "matching_checkins": total, "without_venue_id": unidentified}
        total, results = _venue_page(groups, view, offset)
    return {**extra, "sync": coverage(conn), "years": sorted(years, reverse=True), "total": total, "items": results,
            **({"trip": {"id": trip[0]["trip_id"], "key": trip[0]["key"], "name": trip[0]["name"] or "Unnamed trip"}}
               if trip else {}),
            "next": offset + PAGE_SIZE if offset + PAGE_SIZE < total else None,
            "previous": max(0, offset - PAGE_SIZE) if offset else None}


# Route explicit check-in questions to the owner's local history, including
# observations with no photos. These records stay out of model context.
INTENT = re.compile(r"\bcheck(?:ed|ing)?[ -]?ins?\b", re.I)
_MONTHS = ("january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december")


def history_period(tail):
    """Split off a trailing year with optional month, leaving the rest of the query intact."""
    params = {}
    text = tail.strip(" \t?.!")
    date = re.search(r"(?:^|\s+)(?:(?:in|during|from|for)\s+)?(?:(" + "|".join(_MONTHS) +
                     r")\s+)?((?:19|20)\d\d)$", text, re.I)
    if date:
        params["year"] = date[2]
        if date[1]:
            params["month"] = f"{_MONTHS.index(date[1].lower()) + 1:02d}"
        text = text[:date.start()].strip()
    return text, params


def history_filters(tail):
    """Parse a name, optional area, and month/year after the lookup verb."""
    text, params = history_period(tail)
    text = re.sub(r"^(?:at|for|to)\s+", "", text, flags=re.I)
    if match := re.search(r"(?:^|\s+)(?:in|near|around)\s+(.+)$", text, re.I):
        params["area"] = match[1].strip()
        text = text[:match.start()].strip()
    if text:
        params["q"] = text.strip("\u201c\u201d\"")
    return params


def display_time(row, *, seconds=False):
    when = row["time"][:19 if seconds else 16]
    offset = row["offset_min"]
    if offset is None:
        return when + " UTC (local offset unknown)"
    sign = "-" if offset < 0 else "+"
    return f"{when} UTC{sign}{abs(offset) // 60:02d}:{abs(offset) % 60:02d}"


def answer(conn, question):
    """Answer explicit check-in questions from observations with local citations."""
    match = INTENT.search(question)
    if not match:
        return None
    return lookup(conn, question[:match.start()], question[match.end():])


def _venue_answer(out, params, page):
    rows = page["items"][:6]
    count = page["total"]
    returns = page["view"] == "returns"
    preference = params.get("preference")
    out["evidence"]["checkins"] = [row["id"] for row in rows]
    if not count:
        message = ("No matching venue appears on multiple dates." if returns else
                   "No matching check-ins with a Foursquare venue ID.")
        if preference:
            message = (f"No venue you explicitly {preference} has matching check-ins on multiple dates."
                       if returns else f"No matching check-ins at venues you explicitly {preference}.")
        return {**out, "answer": message}
    header = f"{count:,} matching Foursquare venue" + ("s" if count != 1 else "")
    if preference:
        header += f" you explicitly {preference}"
    header += " · ranked by distinct dates" if returns else " · ranked by check-ins"
    if params.get("area"):
        header += " · approximate area"
    if params.get("photos"):
        header += " · " + PHOTO_FILTERS[params["photos"]]
    if count > len(rows):
        header += " · first six"
    lines = []
    for row in rows:
        dates = (row["first_day"] if row["dates"] == 1 else f"{row['first_day']} to {row['last_day']}")
        utc = " · includes UTC fallback" if row["utc_fallbacks"] else ""
        lines.append(f"- {row['name'] or 'Unknown venue'} · {row['count']} check-in{'s' if row['count'] != 1 else ''}"
                     f" on {row['dates']} date{'s' if row['dates'] != 1 else ''} · {dates}{utc}")
    return {**out, "status": "answered", "answer": "\n".join([header, *lines]),
            "checkin_venues": rows, "checkin_filters": params}


def lookup(conn, prefix, tail, *, trip_key=None, preference=None):
    evidence = {"visits": [], "places": [], "media": [], "checkins": []}
    out = {"status": "unknown", "evidence": evidence, "results": [], "checkins": []}
    view = "venues" if preference else None
    support = None
    if match := re.match(r"^\s*(?:by venue|(?:at )?(?:the most(?: often)?|most often))\b", tail, re.I):
        view, tail = "venues", tail[match.end():]
    elif match := re.match(r"^\s*(?:at )?on (?:multiple|more than one|different) (?:days?|dates?)\b", tail, re.I):
        view, tail = "returns", tail[match.end():]
    elif not preference:
        if match := re.match(r"^\s*(?:by stop|stops?)\b", tail, re.I):
            view, tail = "stops", tail[match.end():]
        if match := re.match(r"^\s*with GPS (?:support|dwells?)\b", tail, re.I):
            view, support, tail = "stops", "gps", tail[match.end():]
        elif match := re.match(r"^\s*with (?:multiple|repeated) check[ -]?ins\b", tail, re.I):
            view, support, tail = "stops", "repeated", tail[match.end():]
    photo_filter = None
    for key, pattern in (
        ("same-day", r"on days with photos but (?:without|no) (?:a )?(?:stop )?links?"),
        ("unlinked", r"(?:without|with no) (?:a )?(?:linked photos?|photo (?:stop )?links?)"),
        ("linked", r"with (?:a )?(?:linked photos?|photo (?:stop )?links?)"),
        ("no-photos", r"(?:on days )?(?:without|with no) (?:any )?photos?"),
    ):
        if clause := re.match(r"^\s*" + pattern + r"\b", tail, re.I):
            photo_filter = key
            tail = tail[clause.end():]
            break
    params = history_filters(tail)
    if view:
        params["view"] = view
    if support:
        params["support"] = support
    if preference:
        params["preference"] = preference
    if photo_filter:
        params["photos"] = photo_filter
    if trip_key is not None:
        params["trip"] = trip_key
    first = bool(re.search(r"\b(first|earliest|oldest)\b", prefix, re.I))
    last = bool(re.search(r"\b(last|latest|most recent)\b", prefix, re.I))
    try:
        page = timeline(conn, {k: [v] for k, v in params.items()}, first=first)
    except (areas.AmbiguousArea, LookupError) as err:
        return {**out, "answer": str(err)}
    except ValueError:
        return {**out, "answer": "Try a shorter venue or area name and an optional year."}
    if view == "stops":
        from . import checkin_stops

        return checkin_stops.answer(out, params, page, first, last)
    if view:
        return _venue_answer(out, params, page)
    count = page["total"]
    if not count:
        scope = "during the recorded trip interval" if trip_key else "in the imported history"
        return {**out, "answer": f"No matching Foursquare check-ins {scope}."}
    items = page["items"][:1 if first or last else 6]
    evidence["checkins"] = [item["id"] for item in items]
    header = f"{count:,} matching Foursquare check-in" + ("s" if count != 1 else "")
    if params.get("area"):
        header += " · approximate area"
    if photo_filter:
        header += " · " + PHOTO_FILTERS[photo_filter]
    if first or last or count > len(items):
        header += " · " + ("earliest" if first else "latest" if last else "newest six")
    lines = []
    for item in items:
        name = item["name"] or "Unknown venue"
        if earlier := item["earlier_names"]:
            name += " · earlier record " + ", ".join(v["name"] for v in earlier)
        lines.append(f"- {display_time(item)} · {name}")
    return {**out, "status": "answered", "answer": "\n".join([header, *lines]),
            "checkins": items, "checkin_filters": params}
