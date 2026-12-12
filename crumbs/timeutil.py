"""Timestamp helpers shared by the stages.

Photo times live in `media_items` as camera wall-clock time
(`captured_local`) plus a recorded UTC offset when the camera wrote one;
`current_media_time` (db.py) adds the estimated offset (tz.py) and the UTC
instant. Visits, trips, stays, and location records carry naive-UTC
strings. Everything that compares times across sources does it in UTC
(AUDIT BUG-06, BUG-09).
"""

from datetime import datetime, timedelta, timezone
import re


def camera_local(ts: str) -> str | None:
    """Validate the wall clock separately so a bad zone cannot discard a real date."""
    local = ts[:19].replace("T", " ")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", local):
        return None
    try:
        datetime.fromisoformat(local)
    except ValueError:
        return None
    return local


def utc_naive(ts: str) -> datetime:
    """Parse a naive-UTC store timestamp as an aware UTC datetime."""
    t = datetime.fromisoformat(ts)
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def utc_ms(ts: str) -> int:
    return int(utc_naive(ts).timestamp() * 1000)


def overnight_instants(start: datetime, end: datetime):
    """Yield one actual local 03:00 per night inside this localized interval.

    Inputs are local datetimes in the same zone. A skipped wall time never
    counts. A repeated 03:00 counts once, even when only the second one lies
    inside the dwell. Naive inputs compare as fixed-offset wall clocks.
    """
    zone = start.tzinfo or timezone.utc
    lower = start.replace(tzinfo=zone).astimezone(timezone.utc)
    upper = end.replace(tzinfo=zone).astimezone(timezone.utc)
    wall = start.replace(hour=3, minute=0, second=0, microsecond=0, tzinfo=None)
    while wall.date() <= end.date():
        for fold in (0, 1):
            stamp = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
            if lower <= stamp <= upper and stamp.astimezone(zone).replace(tzinfo=None) == wall:
                yield (wall.date() - timedelta(days=1)).isoformat(), stamp.replace(tzinfo=None)
                break
        wall += timedelta(days=1)
