"""Repeated visual dish readings, counted by local photo date."""
from collections import defaultdict
import hashlib
import json
from typing import NamedTuple

from . import meals
from .photo_search import folded


class Reading(NamedTuple):
    media_id: int
    date: str
    value: str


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
                photos[term].append(Reading(mid, local[:10], value))
                seen.add(term)
    dishes = []
    for term, rows in photos.items():
        dates = len({r.date for r in rows})
        if dates > 1:
            dishes.append(Dish(term, dates, rows))
    # Input is newest first. Stable sorting breaks ties by most recent photo.
    return sorted(dishes, key=lambda dish: dish.dates, reverse=True)


def matching(dishes, query):
    terms = set(folded(query).split())
    return [dish for dish in dishes if all(t in dish.term for t in terms)]


def report(conn, query=""):
    dishes = matching(collect(conn), query)
    return {"total": len(dishes), "items": [dish.summary() for dish in dishes]}
