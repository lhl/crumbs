"""Tentative meal cues from the local clocks of photos with visible dishes.

An inferred type belongs to a moment. It does not identify a restaurant,
establish an order or show who ate something.
"""
from collections import Counter
from datetime import date
import json
import re

from . import ask, names

ALGO = "meal-v1(visible,local-time)"
KINDS = ("breakfast", "lunch", "dinner", "snack", "drinks")
_DRINK = re.compile(
    r"(?:(?:a |an )?(?:(?:cup|glass|bottle|can) of )?(?:(?:hot|iced|cold|black|green|red|white|milk|draft) )?"
    r"(?:coffee|tea|latte|cappuccino|espresso|americano|beer|wine|sake|cocktail|juice|water|soda|lemonade|matcha)"
    r"|ビール|生ビール|コーヒー|アイスコーヒー|カフェラテ|ワイン|日本酒|紅茶|緑茶|お茶|抹茶)"
)
_SNACK = re.compile(
    r"(?:(?:(?:chocolate|vanilla|matcha|strawberry|soft serve) )?"
    r"(?:ice cream|gelato|shaved ice|cake|cheesecake|cookies?|doughnuts?|donuts?|pudding|chocolate|chips|parfait)"
    r"|かき氷|アイスクリーム|ソフトクリーム|ケーキ|パフェ|プリン)"
)
_GENERIC = {"unknown", "dish", "food", "meal", "drink", "dessert", "unidentified", "other"}


def visible_dishes(labels, data):
    """Filter a food photo's readings for meals and repeated visual evidence."""
    kinds = set(labels.get("evidence_types") or [])
    if (data.get("cannot_determine") or (kinds and "dish" not in kinds)
            or kinds.intersection({"document", "receipt", "menu"})):
        return []
    return [d["name"].strip() for d in data.get("dish_candidates") or []
            if ask.dish_basis(d) == "seen" and (d.get("name") or "").strip()
            and (normalized := names.normalize(d["name"])) not in _GENERIC
            and any(ch.isalpha() for ch in normalized)]


def food_photos(conn, ex, visit_id=None):
    """Map food photo IDs to their time and eligible visible names. Keep excluded photos in counts."""
    where = "AND vm.visit_id=?" if visit_id is not None else ""
    rows = conn.execute(f"""
        SELECT vm.media_id,m.captured_local,c.labels_json
        FROM visit_media vm JOIN media_items m ON m.id=vm.media_id
        JOIN current_classification c ON c.media_id=vm.media_id
        WHERE json_extract(c.labels_json,'$.category')='food' {where}""",
        (visit_id,) if visit_id is not None else ())
    food = {}
    for mid, local, labels in rows:
        food[mid] = local, visible_dishes(json.loads(labels), ex.get(mid) or {})
    return food


def _period(local):
    hour = int(local[11:13])
    if 5 <= hour < 11:
        return "breakfast"
    if 11 <= hour < 15:
        return "lunch"
    if 17 <= hour < 22:
        return "dinner"
    return None


def hint(media, food):
    ids = [mid for mid in media if mid in food and food[mid][1]]
    if not ids:
        return None
    subjects = list(dict.fromkeys(dish for mid in ids for dish in food[mid][1]))
    labels = {names.normalize(s) for s in subjects}
    other = {name for name in labels if not _DRINK.fullmatch(name)}
    if not other:
        kind, basis = "drinks", "visible drinks"
    elif all(_SNACK.fullmatch(name) for name in other):
        kind, basis = "snack", "visible snacks"
    else:
        periods = {_period(food[mid][0]) for mid in ids}
        if None in periods or len(periods) != 1:
            return None
        kind, basis = periods.pop(), "local time and visible dishes"
    return {"kind": kind, "basis": basis, "media": ids, "dishes": subjects, "created_by": ALGO,
            "start": food[ids[0]][0][11:16], "end": food[ids[-1]][0][11:16]}


def report(conn, day=None):
    from . import moments

    if day is not None and date.fromisoformat(day).isoformat() != day:
        raise ValueError("Expected YYYY-MM-DD")
    visits = moments.day_visits(conn, day) if day else None
    ex = ask._latest_extractions(conn, visits)
    food = food_photos(conn, ex)
    counts = Counter()
    hints = []
    total = supported = 0
    for vid, start, _, _, media in moments.partitions(conn):
        if (day and day != start[:10]) or not any(mid in food for mid in media):
            continue
        total += 1
        suggested = hint(media, food)
        if suggested:
            counts[suggested["kind"]] += 1
            supported += 1
            if day:
                hints.append({"visit_id": vid, "date": day, **suggested})
    return {"food_moments": total, "suggested": dict(counts), "unknown": total - supported,
            **({"possibilities": hints} if day else {})}

# Only a stand-alone meal phrase is a time filter. A "breakfast burrito"
# can be a dish at any hour, and "Breakfast Club" may be a venue name.
_PHRASE = re.compile(r"\b(breakfasts?|lunch(?:es)?|dinners?|snacks?|drinks)(?=$|\s+(?:in|on|during|near|around)\b)", re.I)


def query(text):
    hit = _PHRASE.search(text)
    if not hit:
        return None
    kind = next(k for k in KINDS if hit[1].lower().startswith(k))
    rest = text[:hit.start()] + " " + text[hit.end():]
    words = ask._terms(re.sub(r"\b(?:list|show|recent|latest|possible|likely|during|find|see|saw|photos?)\b",
                              " ", rest.lower()))
    return kind, words


def search(conn, kind, words, area, window, ex, limit=6):
    """Newest matching moment per visit, with only its own supporting visual evidence."""
    from . import moments

    food = food_photos(conn, ex)
    visits = {v["id"] for v in conn.execute("SELECT id,center_lat,center_lon FROM visits")
              if ask._in_scope(v, area, None)} if area else None
    found = {}
    for vid, start, end, _, media in moments.partitions(conn):
        if visits is not None and vid not in visits:
            continue
        day = start[:10]
        if window and not window[0] <= day <= window[1]:
            continue
        suggestion = hint(media, food)
        if not suggestion or suggestion["kind"] != kind:
            continue
        supporting = []
        dishes = {}
        for mid in suggestion["media"]:
            for dish in food[mid][1]:
                if all(word in dish.casefold() for word in words):
                    dishes.setdefault(dish.casefold(), dish)
                    if mid not in supporting:
                        supporting.append(mid)
        if supporting:
            found[vid] = (day, suggestion, supporting, list(dishes.values()))
    cards = []
    newest = sorted(found, key=lambda v: (found[v][0], found[v][1]["start"], v), reverse=True)
    for vid in newest[:limit]:
        day, match, supporting, names_ = found[vid]
        clock = match["start"] if match["start"] == match["end"] else match["start"] + "–" + match["end"]
        cards.append({
            "visit_id": vid, "date": day, "moment": f"Possible {kind} · {clock}",
            "place": ask.visit_place(conn, vid), "text_names": [], "media": supporting[:4],
            "dishes": [{"name": name, "basis": "seen"} for name in names_[:6]],
            "food_photos": len(supporting), "match": words, "review": None,
        })
    return cards, len(found)
