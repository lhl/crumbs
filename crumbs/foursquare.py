"""Read only the signed-in owner's check-ins. Never log URLs or raw responses."""

from datetime import datetime, timezone
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

from .config import REPO_ROOT

URL = "https://api.foursquare.com/v2/users/self/checkins"
VERSION = "20231010"
PAGE_SIZE = 250
TOKEN = "FOURSQUARE_ACCESS_TOKEN"


def access_token(env_file=None):
    value = os.environ.get(TOKEN)
    if not value:
        path = env_file or REPO_ROOT / ".env"
        if path.is_file():
            for line in path.read_text().splitlines():
                key, _, val = line.partition("=")
                if key.strip() == TOKEN:
                    value = val.strip().strip("\"'")
                    break
    if not value:
        raise ValueError(f"Set {TOKEN} in the environment or ignored .env")
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def page(token, offset):
    params = urllib.parse.urlencode({"v": VERSION, "limit": PAGE_SIZE, "offset": offset, "oauth_token": token})
    client = urllib.request.build_opener(_NoRedirect(), urllib.request.ProxyHandler({}))
    try:
        with client.open(URL + "?" + params, timeout=30) as response:
            data = json.load(response)
    except urllib.error.HTTPError as e:
        raise ValueError(f"Foursquare HTTP {e.code}. Check authorization or rate limits and retry.") from None
    except (OSError, ValueError, HTTPException):
        raise ValueError("Foursquare request failed. Retry to resume.") from None
    meta = data.get("meta") if isinstance(data, dict) else None
    if not isinstance(meta, dict) or meta.get("code") != 200:
        raise ValueError("Foursquare did not return a successful response")
    return _items(data)


def _items(data):
    if isinstance(data, list):
        return data, len(data)
    try:
        checkins = data.get("response", data)["checkins"]
        items = checkins["items"]
        total = checkins.get("count")
    except (AttributeError, KeyError, TypeError):
        raise ValueError("Expected Foursquare response.checkins.items or an array of check-ins") from None
    if not isinstance(items, list) or (total is not None and (type(total) is not int or total < 0)):
        raise ValueError("Invalid Foursquare page")
    return items, total


def _text(value):
    return (value.strip() or None) if isinstance(value, str) else None


def _record(item):
    if not isinstance(item, dict) or not _text(item.get("id")) or type(item.get("createdAt")) is not int:
        raise ValueError("Invalid Foursquare check-in ID or timestamp")
    try:
        when = datetime.fromtimestamp(item["createdAt"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        raise ValueError("Check-in timestamp out of range") from None
    offset = item.get("timeZoneOffset")
    if offset is not None and (type(offset) is not int or abs(offset) > 14 * 60):
        raise ValueError("Invalid check-in UTC offset")
    venue = item.get("venue") or {}
    if not isinstance(venue, dict):
        raise ValueError("Invalid check-in venue")
    location = venue.get("location") or {}
    if not isinstance(location, dict):
        raise ValueError("Invalid venue location")
    lat, lon = location.get("lat"), location.get("lng")
    if lat is None or lon is None or (lat, lon) == (0, 0):
        lat = lon = None
    elif any(type(v) not in (float, int) or not math.isfinite(v) or abs(v) > bound
             for v, bound in ((lat, 90), (lon, 180))):
        raise ValueError("Invalid venue coordinates")
    if not isinstance(venue.get("categories") or [], list):
        raise ValueError("Invalid venue categories")
    categories = [c for c in venue.get("categories") or [] if isinstance(c, dict)]
    primary = next((c for c in categories if c.get("primary")), categories[0] if categories else {})
    return (item["id"], when, offset, _text(venue.get("id")), _text(venue.get("name")),
            _text(primary.get("name")), lat, lon)


def _store(conn, rows, import_id):
    new = changed = 0
    for row in rows:
        prior = conn.execute(
            "SELECT checked_utc,offset_min,venue_id,venue_name,category,lat,lon FROM checkin_observations "
            "WHERE provider='foursquare' AND external_id=? ORDER BY id DESC LIMIT 1", (row[0],)).fetchone()
        if prior and tuple(prior) == row[1:]:
            continue
        conn.execute("INSERT INTO checkin_observations(provider,external_id,checked_utc,offset_min,"
                     "venue_id,venue_name,category,lat,lon,import_id) VALUES ('foursquare',?,?,?,?,?,?,?,?,?)",
                     (*row, import_id))
        if prior:
            changed += 1
        else:
            new += 1
    return new, changed


def _start(conn, source):
    return conn.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES ('foursquare','checkins',?)",
                        (source,)).lastrowid


def import_file(conn, path: Path):
    items, _ = _items(json.loads(path.read_text()))
    with conn:
        new, changed = _store(conn, map(_record, items), _start(conn, "local JSON"))
    return {"read": len(items), "new": new, "changed": changed}


def sync(conn, full=False, fetch=page, progress=None):
    """Scan newest first. Commit complete pages but advance only a completed sync.

    Re-read the whole boundary page. If new check-ins shift the offset during
    a run, a repeated row is harmless and the next run picks up newer records.
    """
    token = access_token()
    last = conn.execute("SELECT newest_id FROM sync_state WHERE provider='foursquare'").fetchone()
    boundary = last[0] if last and not full else None
    stats = {"pages": 0, "read": 0, "new": 0, "changed": 0}
    seen = set()
    newest = import_id = None
    last_size = 0
    while True:
        items, total = fetch(token, stats["read"])
        if not items:
            if total is not None and stats["read"] < total:
                # The provider can report a larger lifetime count than the
                # readable history. Require both a short page and an empty
                # follow-up. An empty first or middle page is still a failure.
                if not 0 < last_size < PAGE_SIZE:
                    raise ValueError("Incomplete Foursquare page, retry to resume")
                stats["reported_total"] = total
                stats["reported_but_unavailable"] = total - stats["read"]
            break
        last_size = len(items)
        rows = [_record(item) for item in items]
        ids = {row[0] for row in rows}
        if not ids - seen:
            raise ValueError("Foursquare pagination repeated a page")
        seen.update(ids)
        newest = newest or rows[0][0]
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            import_id = import_id or _start(conn, "users/self/checkins")
            new, changed = _store(conn, rows, import_id)
        stats["pages"] += 1
        stats["read"] += len(rows)
        stats["new"] += new
        stats["changed"] += changed
        if progress:
            progress(stats["read"], total)
        if boundary in ids or (total is not None and stats["read"] >= total):
            break
    if newest:
        with conn:
            conn.execute("INSERT OR REPLACE INTO sync_state(provider,newest_id) VALUES ('foursquare',?)", (newest,))
    return stats
