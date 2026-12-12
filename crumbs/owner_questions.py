"""Explicit owner-only history questions. Dispatch before any model call."""

import re

from . import areas, checkins, lodging, names

_STAY = re.compile(r"\b(?:stay(?:s|ed)?|lodgings?|overnights?)\b", re.I)
_HOTEL = re.compile(r"\b(?:my|our|which|what)\s+(?:hotel|hostel|inn)s?\b", re.I)


def intent(question):
    if match := checkins.INTENT.search(question):
        return "checkin", match
    if match := _STAY.search(question) or _HOTEL.search(question):
        return "stay", match
    return None


def answer(conn, question):
    which = intent(question)
    if not which:
        return None
    kind, match = which
    if kind == "checkin":
        result = checkins.answer(conn, question)
        return (result, "Local Foursquare lookup") if result else None
    return _stays(conn, question[:match.start()], question[match.end():]), "Local overnight lookup"


def _item(n):
    confirmed = n["review"]["decision"] == "stay"
    name = n["review"]["name"]
    parts = ["You confirmed · " + (name or "name unknown") if confirmed else "Possible overnight stop"]
    if n["near"]:
        parts.append("near " + n["near"])
    if not confirmed:
        # Even a named booking is intent. Map alternatives stay in the evidence view.
        for field, label in (("plans", "Plan"), ("checkins", "Check-in")):
            clues = list(dict.fromkeys(r["name"] for r in n[field] if r["name"]))
            if clues:
                parts.append(label + " · " + ", ".join(clues[:2]))
    return {"key": n["review"]["key"], "night": n["night"], "confirmed": confirmed,
            "name": name, "summary": " · ".join(parts)}


def _stays(conn, prefix, tail):
    evidence = {"visits": [], "places": [], "media": [], "nights": []}
    out = {"status": "unknown", "evidence": evidence, "results": [], "lodging": []}
    date = re.search(r"(?:^|\s)(?:on\s+|in\s+)?(\d{4}-\d{2}(?:-\d{2})?)[.?!\s]*$", tail, re.I)
    if date:
        tail = tail[:date.start()]
    tail = re.sub(r"^\s*at(?=[\s.?!]|$)", "", tail, flags=re.I)
    params = checkins.history_filters(tail)
    when = date[1] if date else "-".join(params[k] for k in ("year", "month") if k in params)
    name = names.normalize(params.get("q", ""))
    try:
        report = lodging.evidence(conn, area=params.get("area"))
    except areas.AmbiguousArea as err:
        return {**out, "answer": str(err)}
    if not report["has_home"]:
        return {**out, "answer": "I need a home baseline from location history to identify nights away."}
    only_confirmed = re.search(r"\bconfirmed\b", prefix, re.I)
    rows = [n for n in report["nights"] if n["night"].startswith(when)
            and n["review"]["decision"] != "dismiss"
            and (not only_confirmed or n["review"]["decision"] == "stay")
            and (not name or name in names.normalize(n["review"]["name"]))]
    if not rows:
        return {**out, "answer": "No matching overnight stops. Searches by name use your confirmations only."
                if name else "No matching overnight stops in location history."}
    first = re.search(r"\b(first|earliest|oldest)\b", prefix, re.I)
    last = re.search(r"\b(last|latest|most recent)\b", prefix, re.I)
    rows.sort(key=lambda n: n["night"], reverse=not first)
    n_confirmed = sum(n["review"]["decision"] == "stay" for n in rows)
    if not first and not last:
        rows.sort(key=lambda n: n["review"]["decision"] != "stay")
    items = [_item(n) for n in rows[:1 if first or last else 6]]
    evidence["nights"] = [item["key"] for item in items]
    header = f"Nights away · {n_confirmed:,} confirmed · {len(rows) - n_confirmed:,} possible"
    if params.get("area"):
        header += " · approximate area"
    if first or last or len(rows) > len(items):
        header += " · " + ("earliest" if first else "latest" if last else "showing six")
    lines = [f"- {item['night']} · {item['summary']}" for item in items]
    return {**out, "status": "answered" if any(i["confirmed"] for i in items) else "unknown",
            "answer": "\n".join([header, *lines]), "lodging": items}
