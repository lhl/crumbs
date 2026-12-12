"""Bounded trip timelines for owner Ask. Never send owner titles or private legs to a model."""
from collections import defaultdict
import re

from . import areas, checkins, lodging, names, trip_days, trip_names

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


def _itinerary(stops, observations, nights):
    """One row per source date, ordered by its earliest contributing record."""
    days = trip_days.outline(stops, observations, nights)
    first, areas_seen = {}, defaultdict(dict)
    for stop in stops:
        day = stop["date"]
        first.setdefault(day, stop["start"])
        if stop["area"]:
            areas_seen[day][stop["area"]] = None
    for record in observations or []:
        day = record["time"][:10]
        first[day] = min(first.get(day, record["checked_utc"]), record["checked_utc"])
    for night in nights:
        day = night["night"]
        first[day] = min(first.get(day, night["start"]), night["start"])
    for row in days:
        row["areas"] = list(areas_seen[row["day"]])[:4]
    return sorted(days, key=lambda r: first[r["day"]])


def _timeline(conn, prefix, tail):
    tid, name, allowed, when = _filters(conn, tail)
    titles = trip_names.titles(conn)
    windows = {row["id"]: row for row in conn.execute("SELECT id,started_utc,ended_utc FROM trips")}
    nights = defaultdict(list)
    for key, _, night, stamp, _ in lodging.trip_nights(conn):
        nights[key].append({"night": night, "start": stamp})
    grouped = {}
    for row in conn.execute("""
            SELECT tv.trip_id, v.id, v.photo_count AS photos, COALESCE(v.local_date,substr(v.started_at,1,10)) AS date,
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
        if allowed is not None and not any(s["id"] in allowed and (s["date"] or "").startswith(when) for s in stops):
            continue
        days = _itinerary(stops, trip_days.checkins(conn, windows[key]), nights[key])
        if when and not any(d["day"].startswith(when) for d in days):
            continue
        trips.append((title, stops, days))
    first = re.search(r"\b(first|earliest|oldest)\b", prefix, re.I)
    single = first or re.search(r"\b(last|latest|most recent)\b", prefix, re.I)
    if not first:
        trips.sort(key=lambda t: t[1][-1]["start"] or "", reverse=True)
    results = []
    for title, stops, days in trips[:1 if single else LIMIT]:
        results.append({"id": title["trip_id"], "key": title["key"], "name": title["name"] or "Unnamed trip",
                        "source": title["source"], "first": stops[0]["date"], "last": stops[-1]["date"],
                        "stops": len(stops), "photos": sum(s["photos"] for s in stops),
                        "checkins": (sum(d["checkins"] for d in days) if days and days[0]["checkins"] is not None else None),
                        "nights": len(nights[title["trip_id"]]),
                        "days": days[:LIMIT] if single or len(trips) == 1 else [], "day_count": len(days)})
    header = f"{len(trips)} matching trip{'s' if len(trips) != 1 else ''}"
    if len(trips) > len(results):
        header += " · " + ("earliest" if first else "latest" if single else "showing six")
    if allowed is not None:
        header += " · approximate area"
    return header, results


def _counts(item):
    fields = {"stops": "stop", "photos": "photo", "checkins": "check-in", "nights": "GPS night"}
    return " · ".join(f"{item[key]} {label}{'' if item[key] == 1 else 's'}" for key, label in fields.items()
                      if item[key] or key == "stops")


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
    if any(row["checkins"] for row in rows):
        lines.append("Check-ins overlap the trip window in time. Dates use each source's clock.")
    for row in rows:
        lines.append(f"- #{row['id']} · {row['name']} ({row['source']} title) · {row['first']} → {row['last']} · "
                     f"{_counts(row)}")
        for day in row["days"]:
            area = "near " + " → ".join(day["areas"]) if day["areas"] else "area unknown"
            lines.append(f"  {day['day']} · {area} · {_counts(day)}")
        if row["days"] and row["day_count"] > len(row["days"]):
            lines.append(f"  First {LIMIT} of {row['day_count']} recorded days. See History → Trips for the rest.")
    return {**out, "status": "answered", "answer": "\n".join(lines), "trips": rows}
