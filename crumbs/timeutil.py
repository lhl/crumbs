"""Timestamp helpers shared by the stages.

Photo times live in `media_items` as camera wall-clock time
(`captured_local`) plus a recorded UTC offset when the camera wrote one;
`current_media_time` (db.py) adds the estimated offset (tz.py) and the UTC
instant. Visits, trips, stays, and location records carry naive-UTC
strings. Everything that compares times across sources does it in UTC
(AUDIT BUG-06, BUG-09).
"""

from datetime import datetime, timezone


def utc_naive(ts: str) -> datetime:
    """Parse a naive-UTC store timestamp as an aware UTC datetime."""
    t = datetime.fromisoformat(ts)
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def utc_ms(ts: str) -> int:
    return int(utc_naive(ts).timestamp() * 1000)
