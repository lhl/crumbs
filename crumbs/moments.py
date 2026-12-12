"""Moments: finer-grained evidence inside a visit, for multi-step recall.

A visit is one stop (group.py: photos within an hour and 300 m), which can
still span a long lunch and a walk. A "moment" is a run of photos within
one local date and offset with no gap longer than MOMENT_GAP_MIN. `day_timeline` lists the
moments of every stop on a day.
Everything here is read from stored extractions (photo text, dish names);
nothing is inferred beyond grouping by time.
"""

from datetime import datetime, timedelta
import re
from typing import NamedTuple

from .ask import _food_media, _in_scope, dish_basis

MOMENT_GAP_MIN = 20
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


def _photo_text(data: dict) -> tuple[list[str], str, list[dict]]:
    names = [p.get("name") for p in data.get("place_name_candidates") or [] if p.get("name")]
    text = (data.get("visible_text") or "").strip()
    dishes = [d for d in data.get("dish_candidates") or [] if (d.get("name") or "").strip()]
    return names, text, dishes


def visit_moments(conn, visit_id: int, ex: dict) -> list[dict]:
    """Split a visit's photos into moments by time gaps."""
    food = _food_media(conn, visit_id)
    moments = []
    for group in split(conn, visit_id):
        first, end = group[0], group[-1]
        cur = {"visit_id": visit_id, "date": first.local[:10], "start": first.local[11:16], "end": end.local[11:16],
               "offset_min": first.offset, "media": [shot.photo for shot in group],
               "food": [shot.photo for shot in group if shot.photo in food], "names": [], "texts": [], "dishes": []}
        moments.append(cur)
        found = set()
        for shot in group:
            names, text, dishes = _photo_text(ex.get(shot.photo, {}))
            for n in names:
                if n not in cur["names"]:
                    cur["names"].append(n)
            line = text.splitlines()[0].strip()[:40] if text else ""
            if line and line not in cur["texts"] and not any(norm(line) == norm(n) for n in cur["names"]):
                cur["texts"].append(line)
            for d in dishes:
                key = (d["name"].strip().casefold(), dish_basis(d))
                if key not in found:
                    found.add(key)
                    cur["dishes"].append({"name": d["name"].strip(), "basis": key[1], "media_id": shot.photo})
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
    return moments


def moment_line(m: dict) -> dict:
    """Compact form for the model: small enough for many moments in 8k context."""
    out = {"photo_id": m["photo_id"], "time": f"{m['start']}-{m['end']}", "photos": len(m["media"]),
           "food_photos": len(m["food"])}
    if m["names"]:
        out["photo_text_names"] = m["names"][:3]
    if m["texts"]:
        out["photo_text"] = m["texts"][:2]
    if m["dishes"]:
        # Limit names, not evidence types. A menu item may also be visible.
        readings = {}
        for dish in m["dishes"]:
            key = dish["name"].casefold()
            if key in readings or len(readings) < 3:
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
            return {
                "visit_id": m["visit_id"], "date": m["date"], "moment": f"{m['start']}–{m['end']}",
                "photo_id": photo_id,
                "place": {"name": None, "place_id": None, "source": None, "status": None, "rejected": None},
                "text_names": (m["names"] + m["texts"])[:2],
                "dishes": [{"name": d["name"], "basis": d["basis"]} for d in m["dishes"][:6]],
                "media": food_first[:4], "food_photos": len(m["food"]), "match": None, "review": None,
            }
    return None
