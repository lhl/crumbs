"""Bounded trip timelines for owner Ask. Never send owner titles or private legs to a model."""
from itertools import groupby
import re

from . import areas, checkins, names, trip_names

INTENT = re.compile(r"\btrips?\b(?:\s+timeline\b)?", re.I)
LIMIT = 6


def _filters(conn, tail):
    from .ask import calendar_window

    tail = tail.strip(" \t?!.")
    if match := re.fullmatch(r"(?:named|called)\s+(.+)", tail, re.I):
        title = names.normalize(match[1])
        if not title:
            raise ValueError("Specify a trip title after “called”.")
        return None, title, None, ""
    if match := re.fullmatch(r"#([1-9][0-9]{0,18})", tail):
        return int(match[1]), "", None, ""
    date = re.search(r"(?:^|\s+)(?:(?:on|in|during)\s+)?(\d{4}-\d{2}(?:-\d{2})?)$", tail, re.I)
    if date:
        when, tail = date[1], tail[:date.start()]
        calendar_window(when)
    else:
        tail, parts = checkins.history_period(tail)
        when = "-".join(parts[k] for k in ("year", "month") if k in parts)
    visits = None
    if tail:
        place = re.fullmatch(r"(?:to|in|near|through)\s+(.+)", tail, re.I)
        if not place:
            raise ValueError("Try “my trips to Kyoto in 2025”, “trip called Tea trail” or “trip #5”.")
        area = areas.resolve(conn, place[1])
        if area is None:
            raise ValueError("The offline area lookup cannot resolve that name. Try a city, region or country.")
        visits = area["visit_ids"]
    return None, "", visits, when


def _itinerary(stops):
    """Preserve UTC order even if local dates run backwards."""
    days = []
    for day, group in groupby(stops, key=lambda s: s["day"]):
        visits = list(group)
        areas_seen = list(dict.fromkeys(s["area"] for s in visits if s["area"]))
        days.append({"day": day, "areas": areas_seen[:4], "stops": len(visits),
                     "photos": sum(s["photo_count"] for s in visits)})
    return days


def _timeline(conn, prefix, tail):
    tid, name, allowed, when = _filters(conn, tail)
    titles = trip_names.titles(conn)
    grouped = {}
    for row in conn.execute("""
            SELECT tv.trip_id, v.id, v.photo_count, COALESCE(v.local_date,substr(v.started_at,1,10)) AS day,
                   s.area, COALESCE(v.started_utc,v.started_at) AS start
            FROM trip_visits tv JOIN visits v ON tv.visit_id=v.id
            LEFT JOIN segment_visits sv ON sv.visit_id=v.id
            LEFT JOIN current_trip_segments s ON s.id=sv.segment_id AND s.trip_id=tv.trip_id
            ORDER BY start,v.id"""):
        grouped.setdefault(row["trip_id"], []).append(row)
    trips = []
    for key, stops in grouped.items():
        title = titles.get(key)
        if not title or (tid is not None and key != tid) or (name and name not in names.normalize(title["name"])):
            continue
        if not any((allowed is None or s["id"] in allowed) and (s["day"] or "").startswith(when) for s in stops):
            continue
        trips.append((title, stops))
    first = re.search(r"\b(first|earliest|oldest)\b", prefix, re.I)
    single = first or re.search(r"\b(last|latest|most recent)\b", prefix, re.I)
    if not first:
        trips.sort(key=lambda t: t[1][-1]["start"] or "", reverse=True)
    results = []
    for title, stops in trips[:1 if single else LIMIT]:
        days = _itinerary(stops)
        results.append({"id": title["trip_id"], "key": title["key"], "name": title["name"] or "Unnamed trip",
                        "source": title["source"], "first": days[0]["day"], "last": days[-1]["day"],
                        "stops": len(stops), "photos": sum(d["photos"] for d in days),
                        "days": days[:LIMIT] if single or len(trips) == 1 else [], "day_count": len(days)})
    header = f"{len(trips)} matching trip{'s' if len(trips) != 1 else ''}"
    if len(trips) > len(results):
        header += " · " + ("earliest" if first else "latest" if single else "showing six")
    if allowed is not None:
        header += " · approximate area"
    return header, results


def _counts(item):
    return " · ".join(f"{item[key]} {key[:-1] if item[key] == 1 else key}" for key in ("stops", "photos"))


def answer(conn, prefix, tail):
    evidence = {"visits": [], "places": [], "media": [], "trips": []}
    out = {"status": "unknown", "evidence": evidence, "results": [], "trips": []}
    conn.execute("SAVEPOINT trip_question")
    try:
        header, rows = _timeline(conn, prefix, tail)
    except (areas.AmbiguousArea, ValueError) as err:
        return {**out, "answer": str(err)}
    finally:
        conn.execute("RELEASE trip_question")
    if not rows:
        return {**out, "answer": "No matching trips with photo stops. Check History → Trips for the current list."}
    evidence["trips"] = [row["id"] for row in rows]
    lines = [header]
    for row in rows:
        lines.append(f"- #{row['id']} · {row['name']} ({row['source']} title) · {row['first']} → {row['last']} · "
                     f"{_counts(row)}")
        for day in row["days"]:
            area = "near " + " → ".join(day["areas"]) if day["areas"] else "area unknown"
            lines.append(f"  {day['day']} · {area} · {_counts(day)}")
        if row["days"] and row["day_count"] > len(row["days"]):
            lines.append(f"  First {LIMIT} of {row['day_count']} recorded days. See History → Trips for the rest.")
    return {**out, "status": "answered", "answer": "\n".join(lines), "trips": rows}
