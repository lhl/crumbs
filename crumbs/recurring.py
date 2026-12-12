"""Repeated visual dish readings, counted by local photo date."""
from collections import defaultdict
import hashlib
import json
import re
from typing import NamedTuple

from . import meals, trip_names
from .names import folded


class Reading(NamedTuple):
    media_id: int
    local: str
    value: str

    @property
    def date(self):
        return self.local[:10]


class Dish(NamedTuple):
    term: str
    dates: int
    readings: list[Reading]

    def summary(self):
        latest = self.readings[0]
        return {"id": hashlib.sha256(self.term.encode()).hexdigest(), "name": latest.value,
                "dates": self.dates, "photos": len(self.readings), "first": self.readings[-1].date,
                "latest": latest.date, "media_id": latest.media_id}


def collect(conn):
    """Keep one reading of a name per photo. Only dated, grouped food photos qualify."""
    photos = defaultdict(list)
    for mid, local, labels, raw in conn.execute("""
            SELECT m.id,m.captured_local,c.labels_json,e.data_json
            FROM current_extraction e JOIN media_items m ON e.media_id=m.id
            JOIN current_classification c ON c.media_id=m.id
            WHERE m.captured_local IS NOT NULL AND json_extract(c.labels_json,'$.category')='food'
            AND EXISTS (SELECT 1 FROM visit_media WHERE media_id=m.id)
            ORDER BY m.captured_local DESC,m.id DESC"""):
        seen = set()
        for name in meals.visible_dishes(json.loads(labels), json.loads(raw)):
            value = " ".join(name.split())
            term = folded(value)
            if term not in seen:
                photos[term].append(Reading(mid, local, value))
                seen.add(term)
    return _rank(photos)


def _rank(photos):
    dishes = []
    for term, rows in photos.items():
        dates = len({r.date for r in rows})
        if dates > 1:
            dishes.append(Dish(term, dates, rows))
    return sorted(dishes, key=lambda d: (d.dates, d.readings[0].local, d.readings[0].media_id), reverse=True)


def scope(conn, dishes, period="", trip_key=None):
    """Recount dates after filtering. A single date cannot become a repeat."""
    if not period and trip_key is None:
        return dishes, None
    if period:
        from .ask import calendar_window

        if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2})?", period):
            raise ValueError("Expected YYYY or YYYY-MM")
        calendar_window(period)
    allowed = title = None
    if trip_key is not None:
        title = trip_names.by_key(conn, trip_key)
        allowed = {row[0] for row in conn.execute("""
            SELECT media_id FROM trip_visits tv JOIN visit_media vm USING(visit_id)
            WHERE tv.trip_id=?""", (title["trip_id"],))}
    subset = {d.term: [r for r in d.readings if r.date.startswith(period)
                       and (allowed is None or r.media_id in allowed)] for d in dishes}
    return _rank(subset), title["name"] if title else None


def matching(dishes, query):
    terms = set(folded(query).split())
    return [dish for dish in dishes if all(t in dish.term for t in terms)]


def report(conn, query=""):
    dishes = matching(collect(conn), query)
    return {"total": len(dishes), "items": [dish.summary() for dish in dishes]}


def lookup(conn, prefix, tail, *, trip_key=None):
    evidence = {"media": [], "visits": [], "places": []}
    empty = {"status": "unknown", "evidence": evidence, "results": [], "dishes": []}
    prefix = re.sub(r"\b(?:what|which|show|me|list|find|my|our|the|are|please)\b", "", prefix, flags=re.I)
    suffix = re.fullmatch(r"(?:in (?:my|our) photos\s*)?(?:(?:in |during )?([0-9]{4}(?:-[0-9]{2})?))?",
                          tail.strip(" \t?!.,"), re.I)
    help_text = "Try “Repeated dishes”, optionally followed by a year, YYYY-MM or “on my last trip”."
    if prefix.strip(" \t,") or not suffix:
        return {**empty, "answer": help_text}
    period = suffix[1] or ""
    try:
        dishes, _ = scope(conn, collect(conn), period, trip_key)
    except ValueError:
        return {**empty, "answer": help_text}
    filters = {"scope": "recurring"}
    if period:
        filters["period"] = period
    if trip_key:
        filters["trip"] = trip_key
    if not dishes:
        return {**empty, "answer": "No visible dish names repeated on different dates in this selection."}
    shown = dishes[:6]
    evidence["media"] = list(dict.fromkeys(r.media_id for d in shown for r in (d.readings[0], d.readings[-1])))
    items = [d.summary() for d in shown]
    count = f"{len(dishes)} repeated dish name{'s' if len(dishes) != 1 else ''}"
    lines = [count + (f" in {period}" if period else "") + " · Ranked by distinct local dates.",
             "These model readings cannot show who ate or liked a dish."]
    lines.extend(f"- {d['name']} · {d['dates']} dates · {d['photos']} photos · {d['first']} to {d['latest']}"
                 for d in items)
    return {**empty, "status": "answered", "answer": "\n".join(lines), "dishes": items,
            "dish_count": len(dishes), "dish_filters": filters}
