"""Timestamp handling shared by grouping, correlation, and reconciliation.

Stored photo times (`media_items.captured_at`) are mixed: most are naive
camera-local wall time from EXIF, and some carry an explicit UTC offset.
Location records and stays are naive UTC.

`to_utc(ts, offset_hours)` is the one conversion every stage uses (AUDIT
BUG-06):
- offset-aware strings already name an instant, so they are converted with
  `astimezone` and the estimated camera offset is ignored;
- naive strings are camera-local, so the estimated camera offset (hours
  ahead of UTC, from the tz stage; 0 when unknown) is subtracted.
"""

from datetime import datetime, timedelta, timezone


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def to_utc(ts: str, offset_hours: float = 0) -> datetime:
    t = parse(ts)
    if t.tzinfo is not None:
        return t.astimezone(timezone.utc)
    return (t - timedelta(hours=float(offset_hours))).replace(tzinfo=timezone.utc)


def epoch_ms(ts: str, offset_hours: float = 0) -> int:
    return int(to_utc(ts, offset_hours).timestamp() * 1000)


def utc_naive(ts: str) -> datetime:
    """Parse a naive-UTC store timestamp (location records, stays) as aware UTC."""
    t = parse(ts)
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
