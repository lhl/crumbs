"""Capture time of one photo, from EXIF or weaker fallbacks (AUDIT BUG-07, BUG-10).

Used by the importer and by `crumbs backfill-time`. Sources, strongest first,
recorded in `captured_at_source`:

- ``exif``: DateTimeOriginal (else CreateDate), wall-clock time; the UTC
  offset comes from the corresponding tag or an ISO suffix.
- ``filename``: a full date and time in the file name (IMG_20250213_123456,
  PXL_..., "2025-02-13 12.34.56"). Wall-clock, no offset.
- ``path-date``: a YYYY/MM/DD folder (the iCloud export layout). Day
  precision only (`captured_precision = 'day'`): such photos are listed by
  day but never grouped into visits, which need a time of day.

File modification times are not used. Measured on the 51,452 EXIF-dated
photos of the local corpus (2026-11-07): the YYYY/MM/DD folder matches the
EXIF day for 91% of them, the file mtime for only 77%.
"""

import re
from datetime import datetime

from .migrations import parse_offset_min
from .timeutil import camera_local, utc_naive

_FILENAME = re.compile(
    r"(?<!\d)(20\d{2}|19\d{2})[-_.]?(\d{2})[-_.]?(\d{2})[ _T-]{0,3}(?:at )?(\d{2})[-_.:]?(\d{2})[-_.:]?(\d{2})")
_PATH_DATE = re.compile(r"(?:^|/)((?:19|20)\d{2})/(\d{2})/(\d{2})/")


def _norm_exif(ts) -> str | None:
    """'2019:01:02 13:29:49+09:00' -> ('2019-01-02 13:29:49', '+09:00' suffix kept by caller)."""
    if not ts or not isinstance(ts, str) or len(ts) < 19 or ts.startswith("0000"):
        return None
    normalized = ts[:10].replace(":", "-") + ts[10:]
    return normalized if camera_local(normalized) else None


def _valid(y: str, mo: str, d: str, h: str = "0", mi: str = "0", s: str = "0") -> datetime | None:
    try:
        t = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s))
    except ValueError:
        return None
    return t if 1990 <= t.year <= 2100 else None


def from_filename(name: str) -> str | None:
    for m in _FILENAME.finditer(name):
        t = _valid(*m.groups())
        if t:
            return t.strftime("%Y-%m-%d %H:%M:%S")
    return None


def from_path_date(rel_path: str) -> str | None:
    m = _PATH_DATE.search(rel_path)
    t = _valid(*m.groups()) if m else None
    return t.strftime("%Y-%m-%d") if t else None


def gps_utc(row: dict) -> str | None:
    g = _norm_exif(row.get("GPSDateTime"))
    if not g:
        return None
    try:
        return utc_naive(g).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError):
        return None


def capture_fields(rel_path: str, row: dict) -> dict:
    """Column values for `media_items` from one exiftool row and the path."""
    original = _norm_exif(row.get("DateTimeOriginal"))
    raw = original or _norm_exif(row.get("CreateDate"))
    out = {"captured_at": raw, "gps_utc": gps_utc(row), "captured_offset_min": None}
    if raw:
        out.update(captured_at_source="exif", captured_local=raw[:19].replace("T", " "), captured_precision="second")
        tag = "OffsetTimeOriginal" if original else "OffsetTimeDigitized"
        for cand in (row.get(tag), raw[19:]):
            off = parse_offset_min(cand)
            if off is not None:
                out["captured_offset_min"] = off
                break
        return out
    name = rel_path.rsplit("/", 1)[-1]
    t = from_filename(name)
    if t:
        out.update(captured_at_source="filename", captured_local=t, captured_precision="second")
        return out
    d = from_path_date(rel_path)
    if d:
        out.update(captured_at_source="path-date", captured_local=d + " 00:00:00", captured_precision="day")
        return out
    out.update(captured_at_source="none", captured_local=None, captured_precision=None)
    return out
