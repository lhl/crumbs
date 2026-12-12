"""Moments: finer-grained evidence inside a visit, for multi-step recall.

A visit is one stop (group.py: photos within an hour and 300 m), which can
still span a long lunch and a walk. A "moment" is a run of photos within
one local date and offset with no gap longer than MOMENT_GAP_MIN. `day_timeline` lists the
moments of every stop on a day.
The time partition is independent of meals. Readings and tentative meal
cues are attached at query time.
"""

from datetime import datetime, timedelta
import json
import re
from typing import NamedTuple

from .ask import _in_scope, dish_basis, first_line, reading_notice
from . import extract, meals, runs

MOMENT_GAP_MIN = 20
ALGO = f"moments-v1({MOMENT_GAP_MIN}min,local-day,offset)"
_NORM = re.compile(r"[\s\-‐'’`·.,:/()]+")


def norm(s: str) -> str:
    """Lowercase and drop spaces/punctuation so 'Kinkaku-ji' matches 'Kinkakuji'."""
    return _NORM.sub("", (s or "").lower())


class Capture(NamedTuple):
    visit: int
    photo: int
    local: str
    utc: str | None
    offset: int | None


def split(conn, visit_id=None):
    """Use exact elapsed seconds. Keep both sides of a clock change independently addressable."""
    scope = "AND vm.visit_id=?" if visit_id is not None else ""
    rows = conn.execute(f"""
        SELECT vm.visit_id,t.media_id,t.local,t.utc,t.offset_min
        FROM visit_media vm JOIN current_media_time t ON t.media_id=vm.media_id
        WHERE t.precision='second' {scope} ORDER BY vm.visit_id,coalesce(t.utc,t.local),vm.media_id""",
        (visit_id,) if visit_id is not None else ())
    gap = timedelta(minutes=MOMENT_GAP_MIN)
    group: list[Capture] = []
    last = None
    for row in rows:
        shot = Capture(*row)
        instant = datetime.fromisoformat(shot.utc or shot.local)
        if group and last is not None and (shot.visit != group[-1].visit or shot.local[:10] != group[-1].local[:10]
                                           or shot.offset != group[-1].offset or instant - last > gap):
            yield group
            group = []
        group.append(shot)
        last = instant
    if group:
        yield group


def build(conn):
    """Publish complete membership and the revision used to read it in one transaction."""
    with runs.run(conn, "moments", ALGO, {"gap_min": MOMENT_GAP_MIN}) as run:
        conn.execute("DELETE FROM moment_media")
        conn.execute("DELETE FROM moments")
        previous, position, count, photos = None, 0, 0, 0
        for group in split(conn):
            start, end = group[0], group[-1]
            position = position + 1 if start.visit == previous else 1
            previous = start.visit
            moment = conn.execute("""INSERT INTO moments(
                visit_id,position,local_date,offset_min,started_local,ended_local,started_utc,ended_utc,run_id,created_by)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (start.visit, position, start.local[:10], start.offset, start.local, end.local,
                 start.utc, end.utc, run.id, ALGO)).lastrowid
            conn.executemany("INSERT INTO moment_media(moment_id,media_id,position) VALUES (?,?,?)",
                             [(moment, shot.photo, i) for i, shot in enumerate(group, 1)])
            count += 1
            photos += len(group)
        conn.execute("INSERT OR REPLACE INTO moment_snapshot SELECT 1,?,rev FROM moment_revision", (run.id,))
        run.stats = {"moments": count, "photos": photos}
    return run.stats


def partitions(conn, visit_id=None):
    """Use the stored partition when current. Keep standalone grouping and old stores readable."""
    where = "AND m.visit_id=?" if visit_id is not None else ""
    rows = conn.execute(f"""
        SELECT m.visit_id,m.started_local,m.ended_local,m.offset_min,
               (SELECT json_group_array(media_id) FROM (
                  SELECT media_id FROM moment_media WHERE moment_id=m.id ORDER BY position))
        FROM current_moments m WHERE m.created_by=? {where} ORDER BY m.visit_id,m.position""",
        (ALGO, visit_id) if visit_id is not None else (ALGO,))
    found = False
    for vid, start, end, offset, media in rows:
        found = True
        yield vid, start, end, offset, json.loads(media)
    if not found:
        for group in split(conn, visit_id):
            yield group[0].visit, group[0].local, group[-1].local, group[0].offset, [shot.photo for shot in group]


def _photo_text(data: dict) -> tuple[list[str], str, list[dict]]:
    names = [p.get("name") for p in data.get("place_name_candidates") or [] if p.get("name")]
    text = (data.get("visible_text") or "").strip()
    dishes = [d for d in data.get("dish_candidates") or [] if (d.get("name") or "").strip()]
    return names, text, dishes


def visit_moments(conn, visit_id: int, ex: dict) -> list[dict]:
    """Split a visit's photos into moments by time gaps."""
    food = meals.food_photos(conn, ex, visit_id)
    moments = []
    for _, start, end, offset, media in partitions(conn, visit_id):
        cur = {"visit_id": visit_id, "date": start[:10], "start": start[11:16], "end": end[11:16],
               "offset_min": offset, "media": media, "food": [mid for mid in media if mid in food],
               "meal_hint": meals.hint(media, food), "names": [], "texts": [], "dishes": []}
        moments.append(cur)
        found = set()
        for mid in media:
            names, text, dishes = _photo_text(ex.get(mid, {}))
            for n in names:
                if n not in cur["names"]:
                    cur["names"].append(n)
            line = first_line(text)
            if line and line not in cur["texts"] and not any(norm(line) == norm(n) for n in cur["names"]):
                cur["texts"].append(line)
            for d in dishes:
                key = (d["name"].strip().casefold(), dish_basis(d))
                if key not in found:
                    found.add(key)
                    cur["dishes"].append({"name": d["name"].strip(), "basis": key[1], "media_id": mid})
    for m in moments:
        dish_photos = [d["media_id"] for d in sorted(m["dishes"], key=lambda d: d["basis"] != "seen")
                       if d["media_id"] in m["food"]]
        named = [mid for mid in m["media"] if _photo_text(ex.get(mid, {}))[0]]
        m["photo_id"] = (dish_photos or m["food"] or named or m["media"])[0]
        # Photos carrying text (signs, sleeves, menus), one per distinct reading: what
        # look_at_photos re-reads to check a name before it is reported.
        seen, m["text_photos"] = set(), []
        for mid in m["media"]:
            names, text, _ = _photo_text(ex.get(mid, {}))
            key = norm(" ".join(names) or text)
            if key and key not in seen:
                seen.add(key)
                m["text_photos"].append(mid)
        m.update(reading_notice(m["media"], ex, m["names"][:3], _timeline_dishes(m), texts=m["texts"][:2]))
    return moments


def _timeline_dishes(m):
    """Limit names, keeping all evidence types for the first three dishes."""
    names = list(dict.fromkeys(d["name"].casefold() for d in m["dishes"]))[:3]
    return [d for d in m["dishes"] if d["name"].casefold() in names]


def moment_line(m: dict) -> dict:
    """Compact form for the model: small enough for many moments in 8k context."""
    out = {"photo_id": m["photo_id"], "time": f"{m['start']}-{m['end']}", "photos": len(m["media"]),
           "food_photos": len(m["food"])}
    if m["names"]:
        out["photo_text_names"] = m["names"][:3]
    if m["texts"]:
        out["photo_text"] = m["texts"][:2]
    if m.get("uncertain_reading"):
        out["uncertain_reading"] = True
    if hint := m.get("meal_hint"):
        out["possible_meal"] = {"kind": hint["kind"], "basis": hint["basis"]}
    if m["dishes"]:
        readings = {}
        for dish in _timeline_dishes(m):
            key = dish["name"].casefold()
            readings.setdefault(key, (dish["name"][:50], []))[1].append(dish["basis"])
        out["dishes"] = [f"{name} ({', '.join(bases)})" for name, bases in readings.values()]
    if m["text_photos"]:
        out["text_photo_ids"] = m["text_photos"][:3]
    return out


def find_photos(conn, ex: dict, query: str, area=None, window=None, limit=8) -> list[dict]:
    """Photos whose read text (signs, place names, dishes) matches a name or word."""
    q = norm(query)
    if len(q) < 2:
        return []
    tokens = [norm(t) for t in re.split(r"\s+", query) if len(norm(t)) >= 4]
    media_visit = dict(conn.execute("SELECT media_id, visit_id FROM visit_media").fetchall())
    visits = {}
    scored = []
    for mid, data in ex.items():
        vid = media_visit.get(mid)
        if vid is None:
            continue
        names, text, dishes = _photo_text(data)
        hay = norm(" ".join(names) + " " + text + " " + " ".join(d["name"] for d in dishes))
        score = 10 if q in hay else sum(t in hay for t in tokens)
        if not score:
            continue
        if vid not in visits:
            visits[vid] = conn.execute("SELECT * FROM visits WHERE id = ?", (vid,)).fetchone()
        if not _in_scope(visits[vid], area, window):
            continue
        scored.append((score, mid, vid, names, text))
    scored.sort(key=lambda s: -s[0])
    out, seen_visits = [], set()
    ts = dict(conn.execute("SELECT id, captured_local FROM media_items").fetchall())
    for score, mid, vid, names, text in scored:
        if vid in seen_visits and len(out) >= 3:
            continue  # spread hits across visits before repeating one
        seen_visits.add(vid)
        when = ts.get(mid) or ""
        out.append({"photo_id": mid, "visit_id": vid, "date": when[:10] or None, "time": when[11:16] or None,
                    **({"uncertain_reading": True} if extract.uncertain_reading(ex[mid]) else {}),
                    "photo_text": (names[:2] or [text.splitlines()[0][:60] if text else ""])})
        if len(out) >= limit:
            break
    return out


def day_visits(conn, date: str) -> list[int]:
    return [r[0] for r in conn.execute(
        """SELECT vm.visit_id FROM media_items m JOIN visit_media vm ON vm.media_id=m.id
           JOIN visits v ON v.id=vm.visit_id WHERE m.captured_local>=? AND m.captured_local<date(?,'+1 day')
           GROUP BY vm.visit_id ORDER BY coalesce(v.started_utc,v.started_at),vm.visit_id""", (date, date))]


def moment_card(conn, ex: dict, photo_id: int):
    """Evidence card for the moment containing one photo (or None)."""
    row = conn.execute("SELECT visit_id FROM visit_media WHERE media_id = ?", (photo_id,)).fetchone()
    if not row:
        return None
    for m in visit_moments(conn, row[0], ex):
        if photo_id in m["media"]:
            food_first = list(dict.fromkeys([photo_id] + [d["media_id"] for d in m["dishes"]] + m["food"]))
            lines = (m["names"] + m["texts"])[:2]
            dishes = [{"name": d["name"], "basis": d["basis"]} for d in m["dishes"][:6]]
            return {
                "visit_id": m["visit_id"], "date": m["date"], "moment": f"{m['start']}–{m['end']}",
                "photo_id": photo_id,
                "place": {"name": None, "place_id": None, "source": None, "status": None, "rejected": None},
                "text_names": lines, "dishes": dishes,
                **reading_notice(m["media"], ex, lines, dishes, matched=[photo_id], texts=lines),
                "media": food_first[:4], "food_photos": len(m["food"]), "match": None, "review": None,
            }
    return None
