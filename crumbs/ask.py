"""Ask engine (AGT v1.1): answers the demo query families by composing the
local index tools over records only.

Rules (AGT-04): every factual claim in an answer is assembled from stored
records (visits, place candidates, resolutions, extractions, user answers);
unknown is a designed outcome. Intent parsing is deterministic — a Glimmer
tool-calling front-end can replace the parser later without changing the
tools or the answer contract.

Answer contract: {"status": "answered"|"unknown", "answer": text,
"evidence": {"visits", "places", "media"}, "results": [visit card, ...]}.
A visit card carries the visit date, its best place name *with where that
name came from* (you confirmed / you named / sign text + GPS / nearby GPS
candidate), names read in its photos, dishes with their basis (menu, seen,
receipt), evidence photo ids, and the open review question if one exists.

Families, in order:
  C. "what did I have last time I was here?" (with current location)
     -> past visits within 1 km of the given coordinates.
  A. "what did I have / order / eat at <place>?" -> visits linked to that
     place (candidate, confirmed, or named by the user); dishes.
  E. dish / menu-text search, optionally inside an area or month:
     "where did I have the grilled fish in Kyoto?" -> photos whose
     extracted dishes or visible text match, grouped into visits.
  B. "what did I eat in <area> (in <month year>)?" -> food visits inside the
     area, richest evidence first.
  U. "have I been to <X>?" with nothing matching -> designed unknown.
  D. keyword fallback over extraction text.
"""

from calendar import monthrange
from datetime import date
import json
import re

from . import areas, checkins, extract, names, owner_questions, signage
from .geo import haversine_m, visits_within

MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}

# Words that carry intent, not content, for dish/text search.
STOP = set("""
a an the and or of in at on to for from with near by about this that these those it its
i me my we our us you your what whats where when which who how did do does was were is are
been have has had ate eat eating order ordered get got try tried place places restaurant
restaurants food meal meals dish dishes there here last time again good best little ever never any
""".split()) | set(MONTHS)
FOOD_INTENT = (" eat", " ate", " food", " restaurant", " dish", " meal", " order", " had ",
               " have ", " lunch", " dinner", " breakfast", " cafe", " coffee", " place")
BASIS = {"read_on_menu": "menu", "menu text": "menu", "text_on_menu": "menu",
         "read_on_receipt": "receipt", "seen": "seen", "visual": "seen",
         "visible": "seen", "visible_in_image": "seen", "visible_food": "seen"}
CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]+")


# -- query parsing -----------------------------------------------------------

def _window_from_query(q: str):
    iso = re.search(r"\b(\d{4}-\d{1,2}(?:-\d{1,2})?)\b", q)
    if iso:
        return calendar_window(iso[1])
    m = re.search(r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{4})", q)
    if m:
        y, mo = int(m.group(2)), MONTHS[m.group(1)]
        return calendar_window(f"{y}-{mo:02d}")
    m = re.search(r"\b(20\d{2})\b", q)
    if m:
        return (f"{m.group(1)}-01-01", f"{m.group(1)}-12-31")
    return None


def calendar_window(text):
    parts = str(text).strip().split("-")
    if not re.fullmatch(r"\d{4}(?:-\d{1,2}){0,2}", str(text).strip()):
        raise ValueError("Invalid date")
    start = date(*map(int, parts + ["1"] * (3 - len(parts)))).isoformat()
    if len(parts) == 3:
        return start, start
    if len(parts) == 2:
        return start, start[:7] + "-" + str(monthrange(int(parts[0]), int(parts[1]))[1])
    return start, start[:4] + "-12-31"


def _area_query(conn, q: str):
    """Resolve only explicit area phrases. Keep food words and venue names intact."""
    text = q.strip(" ?!.")
    text = re.sub(r"\s+(?:(?:on|in|during)\s+)?(?:(?:" + "|".join(MONTHS) +
                  r")\s+)?20\d\d(?:-\d{1,2}){0,2}$", "", text, flags=re.I)
    # Try the whole phrase first so "in X, Y" can disambiguate cities.
    for match in re.finditer(r"\b(in|near|around|been to|visited|visit)\s+", text, re.I):
        part = text[match.end():].strip()
        if not part or len(part) > 120:
            continue
        area = areas.resolve(conn, part)
        if area:
            return area, text[:match.start()].strip().lower(), match[1].lower()
    return None, text.lower(), None


def _terms(q: str, drop=()):
    """Content words for dish/text search: latin words >= 3 chars (light
    plural stemming) plus CJK runs, minus intent words and named anchors."""
    dropped = " ".join(drop).lower()
    out = []
    for w in re.findall(r"[a-z][a-z'-]{2,}", q):
        if w in STOP or w in dropped.split():
            continue
        if len(w) > 4 and w.endswith("es") and not w.endswith("ses"):
            w = w[:-2]
        elif len(w) > 3 and w.endswith("s"):
            w = w[:-1]
        out.append(w)
    out += [r for r in CJK.findall(q) if r not in dropped]
    return list(dict.fromkeys(out))


# -- record access -----------------------------------------------------------

def _latest_extractions(conn, visit_ids=None):
    """media_id -> parsed extraction (latest row per photo)."""
    out = {}
    sql = "SELECT media_id, data_json FROM current_extraction"
    if visit_ids is not None:
        if not visit_ids:
            return out
        params = ",".join("?" for _ in visit_ids)
        sql += f" WHERE media_id IN (SELECT media_id FROM visit_media WHERE visit_id IN ({params}))"
    for mid, data_json in conn.execute(sql, visit_ids or ()):
        try:
            out[mid] = json.loads(data_json)
        except (TypeError, ValueError):
            continue
    return out


# Restrict time lookups before the outer join. Otherwise SQLite can materialize
# the entire time view once per card. Untimed photos still belong on the card.
VISIT_TIMES = """
    WITH visit_times AS (
        SELECT t.media_id, t.utc, t.local, t.offset_min, t.tz_source
        FROM visit_media vm JOIN current_media_time t ON t.media_id=vm.media_id
        WHERE vm.visit_id=?1
    )
"""


def _visit_media(conn, visit_id):
    return [r[0] for r in conn.execute(
        VISIT_TIMES + """
        SELECT vm.media_id FROM visit_media vm LEFT JOIN visit_times t ON t.media_id=vm.media_id
        WHERE vm.visit_id=?1 ORDER BY coalesce(t.utc,t.local),vm.media_id""", (visit_id,))]


def _food_media(conn, visit_id):
    return {r[0] for r in conn.execute(
        """SELECT vm.media_id FROM visit_media vm
           JOIN current_classification c ON c.media_id = vm.media_id
           WHERE vm.visit_id = ? AND json_extract(c.labels_json, '$.category') = 'food'""", (visit_id,))}


def dish_basis(dish):
    return BASIS.get(dish.get("basis"), dish.get("basis") or "unknown")


def _visit_dishes(media, ex):
    dishes, seen = [], set()
    for mid in media:
        for d in (ex.get(mid) or {}).get("dish_candidates", []) or []:
            name = (d.get("name") or "").strip()
            key = (name.casefold(), dish_basis(d))
            if name and key not in seen:
                seen.add(key)
                dishes.append({"name": name, "basis": key[1]})
    # Menu-read names first: they are text evidence, not appearance guesses.
    return sorted(dishes, key=lambda d: d["basis"] != "menu")


def _visit_text_names(media, ex):
    names = []
    for mid in media:
        for p in (ex.get(mid) or {}).get("place_name_candidates", []) or []:
            n = (p.get("name") or "").strip()
            if n and n not in names:
                names.append(n)
    return names


def first_line(text):
    return text.strip().splitlines()[0].strip()[:40] if isinstance(text, str) and text.strip() else ""


def reading_notice(media, ex, names, dishes, *, matched=(), texts=()):
    """Limit the warning to readings behind a match or a displayed clue."""
    flagged = [mid for mid in media if extract.uncertain_reading(ex.get(mid) or {})]
    if not flagged:
        return {}
    if (set(flagged).intersection(matched) or {n.strip() for n in names}.intersection(_visit_text_names(flagged, ex))
            or (texts and any(first_line(ex[mid].get("visible_text")) in texts for mid in flagged))):
        return {"uncertain_reading": True}
    shown = {(d["name"].casefold(), d["basis"]) for d in dishes}
    if any((d["name"].casefold(), d["basis"]) in shown for d in _visit_dishes(flagged, ex)):
        return {"uncertain_reading": True}
    return {}


def _place_name(conn, place_id):
    r = conn.execute("SELECT name FROM places WHERE id = ?", (place_id,)).fetchone()
    return r[0] if r else None


def visit_place(conn, visit_id):
    """Best place for a visit and where that answer came from. A user's
    answer outranks the model; a rejected candidate is never shown as the
    place. Returns {name, place_id, source, status, rejected}."""
    user = conn.execute(
        "SELECT top_place_id, status, reasons_json FROM visit_resolutions WHERE visit_id = ? AND created_by = 'user'",
        (visit_id,)).fetchone()
    rejected = rejected_name = None
    if user:
        why = json.loads(user["reasons_json"] or "{}")
        # Keep the reviewed label separate from today's mutable directory.
        label = why.get("name") or why.get("subject")
        if user["status"] == "confirmed":
            return {"name": label or _place_name(conn, user["top_place_id"]), "place_id": user["top_place_id"],
                    "source": "you confirmed", "status": "confirmed", "rejected": None}
        if user["status"] == "named":
            source = "check-in you confirmed" if why.get("confirmed_checkin") else "you named it"
            return {"name": why.get("name"), "place_id": None, "source": source,
                    "status": "confirmed", "rejected": None}
        if user["status"] == "rejected":
            rejected = user["top_place_id"]
            rejected_name = label or _place_name(conn, rejected)
    ref = checkins.evidence(conn, visit_id)
    if ref and not user:
        source = "nearby check-in"
        if ref["alternative"] and ref["alternative"] != ref["name"]:
            source += f", map suggests {ref['alternative']}"
        return {"name": ref["name"], "place_id": ref["place_id"], "source": source,
                "status": "candidate-checkin", "rejected": None}
    algo = conn.execute(
        "SELECT top_place_id, status, reasons_json FROM visit_resolutions "
        "WHERE visit_id = ? AND created_by != 'user' ORDER BY id DESC LIMIT 1", (visit_id,)).fetchone()
    if algo and algo["top_place_id"] and algo["status"] in ("candidate-strong", "candidate-weak") \
            and algo["top_place_id"] != rejected:
        ranked = (json.loads(algo["reasons_json"] or "{}") or {}).get("ranked", [])
        why = " ".join(ranked[0]["why"]) if ranked else ""
        source = "sign text + GPS" if "signage" in why else "nearby (GPS)"
        if "signage" in why:
            flags = signage.reading_flags(conn, visit_id).get(algo["top_place_id"])
            if flags and flags["flagged"] == flags["matched"]:
                source = "uncertain sign text + GPS"
        return {"name": _place_name(conn, algo["top_place_id"]), "place_id": algo["top_place_id"],
                "source": source, "status": algo["status"], "rejected": rejected_name}
    return {"name": None, "place_id": None, "source": None, "status": "unknown",
            "rejected": rejected_name}


def visit_card(conn, visit_id, ex=None, matched_media=(), match=None):
    ex = ex if ex is not None else _latest_extractions(conn, [visit_id])
    media = _visit_media(conn, visit_id)
    dishes = _visit_dishes(media, ex)
    if match:
        # Dishes that matched the question first, so the card shows why it is here.
        dishes.sort(key=lambda d: -sum(t in d["name"].lower() for t in match))
    v = conn.execute("SELECT * FROM visits WHERE id = ?", (visit_id,)).fetchone()
    food = _food_media(conn, visit_id)
    matched_media = list(matched_media)
    ordered = list(dict.fromkeys(matched_media +
                                 [m for m in media if m in food or m in ex]))
    q = conn.execute("SELECT id, question, kind, subject, place_id, media_id FROM review_questions WHERE visit_id = ? AND status = 'open' "
                     "ORDER BY id LIMIT 1", (visit_id,)).fetchone()
    place = visit_place(conn, visit_id)
    text_names = _visit_text_names(media, ex)[:3]
    return {
        "visit_id": visit_id,
        "date": (v["started_at"] or "")[:10] or None,
        "place": place,
        "checkin": checkins.evidence(conn, visit_id),
        "text_names": text_names,
        "dishes": dishes[:6],
        **reading_notice(media, ex, text_names, dishes[:6], matched=matched_media),
        "media": ordered[:4],
        "food_photos": len(food),
        "match": match,
        "review": {"question_id": q["id"], "question": q["question"], "kind": q["kind"],
                   "subject": q["subject"], "place_id": q["place_id"], "media_id": q["media_id"]}
                  if q and place["status"] != "confirmed" else None,
    }


def _card_line(c):
    p = c["place"]
    if p["name"]:
        place = f"{p['name']}" + (" ✓" if p["status"] == "confirmed" else "?") + f" ({p['source']})"
    elif c["text_names"]:
        place = f"unconfirmed — photo text reads '{c['text_names'][0]}'"
    else:
        place = "unnamed place"
    dishes = ", ".join(f"{d['name']} [{d['basis']}]" for d in c["dishes"][:4])
    clues = " · ".join(f"{k.replace('_', ' ')} · {v}" for k, v in c.get("visual_clues", {}).items())
    period = f" · {c['moment']}" if c.get("moment") else ""
    return (f"- {c['date'] or 'undated'}{period} · {place}" + (f" — {dishes}" if dishes else "")
            + (" · Check uncertain photo readings" if c.get("uncertain_reading") else "")
            + (f" — Model clues · {clues}" if clues else ""))


def _answer(header, cards, extra_evidence=None):
    evidence = {"visits": [c["visit_id"] for c in cards],
                "places": [c["place"]["place_id"] for c in cards if c["place"]["place_id"]],
                "media": [m for c in cards for m in c["media"]]}
    if extra_evidence:
        evidence.update(extra_evidence)
    return {"status": "answered", "answer": "\n".join([header] + [_card_line(c) for c in cards]),
            "evidence": evidence, "results": cards}


def _unknown(text):
    return {"status": "unknown", "answer": text, "evidence": {"visits": [], "places": [], "media": []}, "results": []}


def _in_scope(v, area, window):
    if window and not (v["started_at"] and window[0] <= v["started_at"][:10] <= window[1]):
        return False
    if area:
        if "visit_ids" in area:
            return v["id"] in area["visit_ids"]
        if v["center_lat"] is None:
            return False
        return haversine_m(area["lat"], area["lon"], v["center_lat"], v["center_lon"]) <= area["radius_m"]
    return True


def _scope_text(area, window):
    text = f" in {area['name']}" if area else ""
    if area and "visit_ids" in area:
        text += " (approximate area)"
    if window:
        whole_year = window[0][5:] == "01-01" and window[1][5:] == "12-31"
        digits = 10 if window[0] == window[1] else (4 if whole_year else 7)
        text += f" ({window[0][:digits]})"
    return text


# -- families ----------------------------------------------------------------

def _dish_search(conn, terms, area, window, ex):
    """Photos whose extracted dish names (weight 2) or visible text (1) match
    the terms, grouped into visits; every term must match somewhere in the
    visit so 'grilled fish' does not return every grilled thing."""
    per_visit = {}
    media_visit = dict(conn.execute("SELECT media_id, visit_id FROM visit_media").fetchall())
    for mid, data in ex.items():
        vid = media_visit.get(mid)
        if vid is None:
            continue
        dish_text = " ".join((d.get("name") or "") for d in data.get("dish_candidates", []) or []).lower()
        text = (data.get("visible_text") or "").lower()
        hit_terms, score = set(), 0
        for t in terms:
            if t in dish_text:
                hit_terms.add(t)
                score += 2
            elif t in text:
                hit_terms.add(t)
                score += 1
        if len(terms) > 1 and hit_terms == set(terms):
            score += 4 * len(terms)  # the whole phrase in one photo beats terms spread over a visit
        if hit_terms:
            agg = per_visit.setdefault(vid, {"score": 0, "terms": set(), "media": []})
            agg["score"] += score
            agg["terms"] |= hit_terms
            agg["media"].append(mid)
    ranked = []
    for vid, agg in per_visit.items():
        if agg["terms"] != set(terms):
            continue
        v = conn.execute("SELECT * FROM visits WHERE id = ?", (vid,)).fetchone()
        if v is None or not _in_scope(v, area, window):
            continue
        ranked.append((agg["score"], v["started_at"] or "", vid, agg["media"]))
    ranked.sort(key=lambda r: (-r[0], r[1]))
    return [(vid, media) for _, _, vid, media in ranked]


def _venue_query(q):
    """A registry can contain names like 'Have', 'Grilled Fish' and 'Taipei'.
    Only an explicit venue phrase is eligible for matching against it."""
    match = re.search(r"\b(?:at|been to|visit|visited)\s+(.+)", q.strip())
    if not match:
        return None
    text = match.group(1).strip(" ?!.")
    return text or None


def venue_cards(conn, query, ex=None, *, fragment=False, area=None, window=None):
    """Prefer the best supported name across all branches. Only fall back to
    literal nearby candidates in the absence of a linked stop. An owner
    rejection or different confirmed venue rules out that fallback."""
    needle = names.normalize(query)
    if len(needle) < 2:
        return [], []
    # Search the small set of linked names, including aliases. Consult the
    # canonical choice before showing any result so rejections stay effective.
    rows = conn.execute(
        """SELECT v.*,p.id AS pid,p.name,p.names_json,
                  COALESCE(json_extract(u.reasons_json,'$.name'),
                           json_extract(u.reasons_json,'$.subject')) AS own_name,
                  c.venue_name
           FROM visits v LEFT JOIN visit_resolutions u ON u.visit_id=v.id AND u.created_by='user'
           LEFT JOIN visit_resolutions r ON r.visit_id=v.id AND r.created_by LIKE 'reconcile-%'
                AND r.status IN ('candidate-strong','candidate-weak')
           LEFT JOIN current_visit_checkins l ON l.visit_id=v.id
           LEFT JOIN checkin_observations c ON c.id=l.checkin_id
           LEFT JOIN places p ON p.id=COALESCE(u.top_place_id,l.place_id,r.top_place_id)
           WHERE u.id IS NOT NULL OR r.id IS NOT NULL OR l.visit_id IS NOT NULL
           ORDER BY COALESCE(v.started_utc,v.started_at) DESC""")
    exact, partial = [], []
    for v in rows:
        if not _in_scope(v, area, window):
            continue
        aliases = names.place_names(v) if v["pid"] is not None else []
        possible = [v["own_name"], v["venue_name"], *aliases]
        if not any(needle in names.normalize(n) for n in possible if n):
            continue
        place = visit_place(conn, v["id"])
        if not place["name"]:
            continue
        valid = [names.normalize(place["name"])]
        if place["place_id"] and place["place_id"] == v["pid"]:
            valid.extend(names.normalize(n) for n in aliases)
        if needle in valid:
            exact.append(v["id"])
        elif fragment and any(needle in text for text in valid):
            partial.append(v["id"])
    primary = exact or partial
    if primary:
        return [visit_card(conn, vid, ex) for vid in primary], []
    if not names.specific(names.core(query)):
        return [], []
    nearby = []
    for v in conn.execute(
            """SELECT DISTINCT v.* FROM places p JOIN visit_place_candidates vc ON vc.place_id=p.id
               JOIN visits v ON v.id=vc.visit_id
               WHERE p.name=? COLLATE NOCASE AND (vc.distance_m<=120 OR vc.evidence!='gps')
               AND NOT EXISTS (SELECT 1 FROM visit_resolutions u WHERE u.visit_id=v.id AND u.created_by='user')
               ORDER BY v.started_at DESC""", (query,)):
        if _in_scope(v, area, window):
            card = visit_card(conn, v["id"], ex)
            if card["food_photos"]:
                nearby.append(card)
    return [], nearby


def food_visit_cards(conn, scope, window, ex):
    """Food visits inside an area/window, best-evidenced first."""
    picked = []
    for v in conn.execute("SELECT * FROM visits WHERE center_lat IS NOT NULL ORDER BY started_at"):
        if _in_scope(v, scope, window):
            c = visit_card(conn, v["id"], ex)
            if c["food_photos"] or c["dishes"]:
                picked.append(c)
    picked.sort(key=lambda c: (-(c["place"]["status"] == "confirmed") - bool(c["place"]["name"]) - bool(c["dishes"]),
                               c["date"] or ""))
    return picked


def ask(conn, question: str, lat=None, lon=None, *, approximate=False) -> dict:
    if local := owner_questions.answer(conn, question):
        return local[0]
    q = " " + question.lower().strip() + " "
    # Family C: last time I was here (needs the owner's current location)
    if ("last time" in q or "was here" in q or "near me" in q) and lat is not None and lon is not None:
        rows = [v["id"] for _, v in visits_within(conn, lat, lon, 1000, newest=True, approximate=approximate)[:5]]
        if not rows:
            return _unknown("No past visits found within 1 km of your current location.")
        ex = _latest_extractions(conn, rows)
        return _answer("Your past visits near here:", [visit_card(conn, vid, ex) for vid in rows])

    try:
        window = _window_from_query(q)
    except ValueError:
        return _unknown("Use a calendar date such as 2025-11-24.")
    try:
        area, content, prep = _area_query(conn, question)
    except areas.AmbiguousArea as err:
        return _unknown(str(err))
    been_to = re.search(r"\bbeen (?:to|in)\s+(.+?)[ ?!.]*$", q.strip())
    venue = _venue_query(content)
    if venue in ("breakfast", "lunch", "dinner"):
        venue = None
    if area and (prep in ("been to", "visit", "visited") or (been_to and not venue)):
        visits = [v["id"] for v in conn.execute("SELECT * FROM visits WHERE center_lat IS NOT NULL ORDER BY started_at,id")
                  if _in_scope(v, area, window)]
        if not visits:
            return _unknown(f"No visits{_scope_text(area, window)} in your history.")
        count = "1 stop" if len(visits) == 1 else f"{len(visits)} stops"
        return _answer(f"I found {count}{_scope_text(area, window)}.",
                       [visit_card(conn, vid) for vid in visits[:10]])

    # Family A: explicit venue lookup. Never scan the registry for ordinary
    # query words or pick the first alphabetical branch.
    if venue:
        primary, close = venue_cards(conn, venue, area=area, window=window)
        if primary:
            return _answer("Matching stops (✓ confirmed, ? suggested):", primary[:8])
        if close:
            return _answer(f"No visit resolves to {venue}. It is a close candidate for these food visits:", close[:8])
        return _unknown(f"No visits are linked to {venue}{_scope_text(area, window)} yet.")
    if been_to:
        return _unknown(f"No visits found for '{been_to[1]}' in your history.")

    # A place as an area anchor needs a unique location. A chain's first
    # registry row would put the radius around an arbitrary branch.
    nearby = re.search(r"\bnear\s+(.+?)[ ?!.]*$", q.strip())
    if nearby and not area:
        anchors = conn.execute("SELECT name,lat,lon FROM places WHERE name=? COLLATE NOCASE LIMIT 2",
                               (nearby[1],)).fetchall()
        if len(anchors) != 1:
            return _unknown("I need one known place or a current location to search nearby.")
        area = {**dict(anchors[0]), "radius_m": 2000}

    from . import meals

    # A time-of-day suggestion must not match a menu from elsewhere in the stop.
    ex = _latest_extractions(conn)
    if meal := meals.query(content):
        kind, words = meal
        cards, total = meals.search(conn, kind, words, area, window, ex)
        if not cards:
            return _unknown(f"No matching photos suggest {kind}{_scope_text(area, window)}.")
        scope = _scope_text(area, window)
        return _answer(f"Possible {kind}{scope} · {total} matching stop{'s' if total != 1 else ''}. "
                       "Photo clues alone cannot confirm what you ate.", cards)

    # Family E: dish / menu-text search
    terms = _terms(content, drop=[area["name"]] if nearby and area else [])
    if terms:
        hits = _dish_search(conn, terms, area, window, ex)
        if hits:
            cards = [visit_card(conn, vid, ex, matched_media=media, match=terms) for vid, media in hits[:6]]
            return _answer(f"Visits whose dishes or menu text mention {' + '.join(repr(t) for t in terms)}"
                           f"{_scope_text(area, window)}:", cards)
        if area or window or any(w in q for w in FOOD_INTENT):
            return _unknown(f"Nothing in your extracted dishes or menu text mentions {' + '.join(repr(t) for t in terms)}"
                            f"{_scope_text(area, window)}. That doesn't prove you never had it — only food photos "
                            "with readable menus or visible dishes are indexed.")

    # Family B: food visits in an area / window
    if (area or window) and any(w in q for w in FOOD_INTENT):
        picked = food_visit_cards(conn, area, window, ex)
        if not picked:
            return _unknown(f"No food visits found{_scope_text(area, window)}.")
        return _answer(f"Food visits{_scope_text(area, window)} · {len(picked)} found", picked[:8])

    if area:
        return _unknown(f"No matching food records{_scope_text(area, window)}.")

    # Family D: keyword fallback across extraction text
    words = [w for w in re.findall(r"[a-z]{4,}", q) if w not in STOP]
    hits = [mid for mid, data in ex.items() if words and any(w in json.dumps(data, ensure_ascii=False).lower() for w in words)]
    if hits:
        return {"status": "answered",
                "answer": f"Found {len(hits)} photos whose extracted text mentions {', '.join(words[:3])}.",
                "evidence": {"visits": [], "places": [], "media": hits[:10]}, "results": []}
    return _unknown("I don't have records that answer that yet. Try a dish, a place name, a city, or a month and year.")
