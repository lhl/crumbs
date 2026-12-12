"""Home periods and away-from-home days (AUDIT BUG-12; FEAT-TRP groundwork).

Home is where you sleep most often. Each night (local 22:00-06:00, a time
after midnight belonging to the previous evening) gets one location: the
~1 km cell with the most observations that night, from photos (camera
wall-clock time) and location records (UTC, converted with the zone at the
point). Per calendar month, the cell whose 3x3 neighborhood holds the most
nights is that month's home candidate when it holds at least MIN_NIGHTS.

Consecutive months with homes within MERGE_KM form a home period, kept when
it spans 2+ months or has 10+ nights; a lone month dominated by one hotel
is a trip, not a move. Dates outside every period take the nearest
earlier period (else the first one).

A day is *away* when something observed that day (a stop with GPS or a
location record) is more than AWAY_KM from that day's home, *home* when
there are observations and none is that far, and *unknown* otherwise.
"""

import hmac
import json
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from statistics import median

from zoneinfo import ZoneInfo

from .geo import cell, haversine_m
from .timeutil import utc_naive

ALGO = "home-v2(local-nights,month,3x3,min=4)"
NIGHT_START, NIGHT_END = 22, 6
MIN_NIGHTS = 4
MERGE_KM = 2.0
AWAY_KM = 75.0


def _night_of(local: datetime) -> date | None:
    if local.hour >= NIGHT_START:
        return local.date()
    if local.hour < NIGHT_END:
        return local.date() - timedelta(days=1)
    return None


def observations(conn):
    """(local datetime, lat, lon) from photos and the location track."""
    from .tz import zone_at

    out = []
    for r in conn.execute(
            "SELECT t.local, m.gps_lat, m.gps_lon FROM current_media_time t JOIN media_items m ON m.id = t.media_id "
            "WHERE m.gps_lat IS NOT NULL AND t.precision = 'second'"):
        out.append((datetime.fromisoformat(r[0]), r[1], r[2]))
    for ts, lat, lon in conn.execute(
            "SELECT recorded_at, lat, lon FROM location_records WHERE accuracy_m IS NULL OR accuracy_m <= 200 "
            "GROUP BY ts_ms, lat, lon ORDER BY min(id)"):
        zone = zone_at(lat, lon)
        if zone:
            local = utc_naive(ts).astimezone(ZoneInfo(zone)).replace(tzinfo=None)
            out.append((local, lat, lon))
    return out


def detect_periods(obs) -> list[dict]:
    nights: dict[date, Counter] = defaultdict(Counter)
    points: dict[tuple, list] = defaultdict(list)
    for local, lat, lon in obs:
        n = _night_of(local)
        if n is None:
            continue
        c = cell(lat, lon)
        nights[n][c] += 1
        points[(n, c)].append((lat, lon))
    night_cell = {n: cnt.most_common(1)[0][0] for n, cnt in nights.items()}

    by_month: dict[str, Counter] = defaultdict(Counter)
    for n, c in night_cell.items():
        by_month[n.strftime("%Y-%m")][c] += 1
    months = []
    for m in sorted(by_month):
        counts = by_month[m]
        best, best_n = None, 0
        for c in counts:
            n3 = sum(counts.get((c[0] + i, c[1] + j), 0) for i in (-1, 0, 1) for j in (-1, 0, 1))
            if n3 > best_n or (n3 == best_n and best is not None and counts[c] > counts[best]):
                best, best_n = c, n3
        if best is None or best_n < MIN_NIGHTS:
            continue
        pts = [p for n, c in night_cell.items() if n.strftime("%Y-%m") == m
               and abs(c[0] - best[0]) <= 1 and abs(c[1] - best[1]) <= 1 for p in points[(n, c)]]
        months.append({"month": m, "lat": median(p[0] for p in pts), "lon": median(p[1] for p in pts), "nights": best_n})

    periods: list[dict] = []
    for mo in months:
        last = periods[-1] if periods else None
        if last and _next_month(last["months"][-1]) == mo["month"] and \
                haversine_m(last["lat"], last["lon"], mo["lat"], mo["lon"]) <= MERGE_KM * 1000:
            last["months"].append(mo["month"])
            last["nights"] += mo["nights"]
            last["_pts"].append((mo["lat"], mo["lon"]))
        else:
            periods.append({"months": [mo["month"]], "nights": mo["nights"], "lat": mo["lat"], "lon": mo["lon"],
                            "_pts": [(mo["lat"], mo["lon"])]})
    kept = [p for p in periods if len(p["months"]) >= 2 or p["nights"] >= 10]
    for p in kept:
        pts = p.pop("_pts")
        p["lat"], p["lon"] = median(x[0] for x in pts), median(x[1] for x in pts)
        p["started_on"] = p["months"][0] + "-01"
        y, m = map(int, p["months"][-1].split("-"))
        p["ended_on"] = (date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)).isoformat()
    return kept


def _next_month(m: str) -> str:
    y, mo = map(int, m.split("-"))
    return f"{y + mo // 12:04d}-{mo % 12 + 1:02d}"


def reviewed_periods(conn):
    """Associate owner decisions only with the exact local evidence summary."""
    key = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    reviews = {r["period_key"]: r for r in conn.execute("SELECT * FROM current_home_reviews")}
    for row in conn.execute("SELECT * FROM home_periods ORDER BY started_on,id"):
        anchor = [row[k] for k in ("started_on", "ended_on", "center_lat", "center_lon", "nights",
                                   "months_json", "created_by")]
        period_key = hmac.digest(key, b"home:" + json.dumps(anchor).encode(), "sha256").hex()
        answer = reviews.get(period_key)
        yield {**dict(row), "key": period_key, "revision": answer["id"] if answer else 0,
               "decision": answer["decision"] if answer else None}


def active_index(conn):
    """Use the same effective home periods for trips, lodging and trip legs."""
    return HomeIndex([r for r in reviewed_periods(conn) if r["decision"] != "exclude"])


class HomeIndex:
    """home(date) -> (period_id, lat, lon) by nearest earlier period."""

    def __init__(self, periods: list[dict]):
        self.periods = sorted(periods, key=lambda p: p["started_on"])
        self.starts = [p["started_on"] for p in self.periods]

    def at(self, d: str):
        if not self.periods:
            return None
        i = bisect_right(self.starts, d) - 1
        return self.periods[max(i, 0)]


def write_periods(conn, periods: list[dict]) -> None:
    conn.execute("DELETE FROM home_periods WHERE created_by LIKE 'home-%'")

    for p in periods:
        cur = conn.execute(
            "INSERT INTO home_periods (started_on, ended_on, center_lat, center_lon, nights, months_json, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (p["started_on"], p["ended_on"], p["lat"], p["lon"], p["nights"], json.dumps(p["months"]), ALGO))
        p["id"] = cur.lastrowid
