"""Read only the signed-in owner's check-ins. Never log URLs or raw responses."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from .config import REPO_ROOT

URL = "https://api.foursquare.com/v2/users/self/checkins"
VERSION = "20231010"
PAGE_SIZE = 250
TOKEN = "FOURSQUARE_ACCESS_TOKEN"


def _valid_token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value):
        raise ValueError("Invalid Foursquare user token")
    return value


def _tokens(lines):
    for line in lines:
        key, sep, val = line.partition("=")
        if sep and key.strip().removeprefix("export ").strip() == TOKEN:
            val = val.strip()
            if len(val) >= 2 and val[0] in ("'", '"') and val[0] == val[-1]:
                val = val[1:-1]
            yield _valid_token(val)


@contextmanager
def _env_file(path, *, append=False):
    """Check the open descriptor, never a pathname checked before opening."""
    import fcntl

    flags = os.O_NOFOLLOW | os.O_NONBLOCK
    flags |= (os.O_CREAT | os.O_APPEND | os.O_RDWR) if append else os.O_RDONLY
    with os.fdopen(os.open(path, flags, 0o600), "a+b" if append else "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_mode & 0o077):
            raise ValueError("Expected a regular, owner-only .env file (mode 600)")
        fcntl.flock(stream, fcntl.LOCK_EX if append else fcntl.LOCK_SH)
        stream.seek(0)
        yield stream


def import_credentials(source: Path):
    """Append only the legacy owner token to the ignored, private checkout .env."""
    try:
        value = json.loads(source.expanduser().read_bytes())["token"]
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("Expected a JSON object with a user token") from None
    _valid_token(value)
    if os.environ.get(TOKEN) and os.environ[TOKEN] != value:
        raise ValueError(f"Another {TOKEN} is active in this environment")
    if subprocess.run(["git", "check-ignore", "-q", "--", ".env"], cwd=REPO_ROOT,
                      stderr=subprocess.DEVNULL).returncode:
        raise ValueError("Import requires a Crumbs checkout where .env is ignored")
    with _env_file(REPO_ROOT / ".env", append=True) as stream:
        content = stream.read()
        existing = list(_tokens(content.decode().splitlines()))
        if existing:
            if existing != [value]:
                raise ValueError(f"Check the existing {TOKEN} in .env before importing")
            return False
        prefix = "\n" if content and not content.endswith(b"\n") else ""
        stream.write(f"{prefix}{TOKEN}={value}\n".encode())
        stream.flush()
        os.fsync(stream.fileno())
        return True


def access_token(env_file=None):
    value = os.environ.get(TOKEN)
    if value:
        return _valid_token(value)
    try:
        with _env_file(env_file or REPO_ROOT / ".env") as stream:
            entries = list(_tokens(stream.read().decode().splitlines()))
    except FileNotFoundError:
        entries = []
    except (OSError, ImportError, UnicodeError):
        raise ValueError(f"Cannot safely read .env. Check permissions or set {TOKEN} in the environment") from None
    if not entries:
        raise ValueError(f"Set {TOKEN} in the environment or ignored .env")
    if len(entries) != 1:
        raise ValueError(f"Expected one {TOKEN} assignment in .env")
    return entries[0]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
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
    if not isinstance(items, list) or (total is not None and (type(total) is not int or not 0 <= total < 2**63)):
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
    elif any(type(v) not in (float, int) or not -bound <= v <= bound
             for v, bound in ((lat, 90), (lon, 180))):
        raise ValueError("Invalid venue coordinates")
    if not isinstance(venue.get("categories") or [], list):
        raise ValueError("Invalid venue categories")
    categories = [c for c in venue.get("categories") or [] if isinstance(c, dict)]
    primary = next((c for c in categories if c.get("primary")), categories[0] if categories else {})
    return (item["id"], when, offset, _text(venue.get("id")), _text(venue.get("name")),
            _text(primary.get("name")), lat, lon)


def _store(conn, rows, import_id, *, archive=False, historical=False):
    """File imports supply their digest batch. Live pages share a batch from the first write."""
    new = changed = recovered = 0
    for row in rows:
        prior = conn.execute(
            "SELECT checked_utc,offset_min,venue_id,venue_name,category,lat,lon FROM checkin_observations "
            "WHERE provider='foursquare' AND external_id=? AND historical=0 "
            "ORDER BY id DESC LIMIT 1", (row[0],)).fetchone()
        if prior and tuple(prior) == row[1:]:
            continue
        if prior and archive and conn.execute(
            """SELECT 1 FROM checkin_observations WHERE provider='foursquare' AND external_id=?
               AND checked_utc IS ? AND offset_min IS ? AND venue_id IS ? AND venue_name IS ?
               AND category IS ? AND lat IS ? AND lon IS ? LIMIT 1""", row).fetchone():
            continue  # the same old version may also occur in an overlapping export
        earlier = historical and prior is not None
        if import_id is None:
            import_id = _start(conn, "users/self/checkins")
        conn.execute("INSERT INTO checkin_observations(provider,external_id,checked_utc,offset_min,"
                     "venue_id,venue_name,category,lat,lon,import_id,historical) VALUES ('foursquare',?,?,?,?,?,?,?,?,?,?)",
                     (*row, import_id, earlier))
        if earlier:
            recovered += 1
        elif prior:
            changed += 1
        else:
            new += 1
    return new, changed, recovered, import_id


def _start(conn, source):
    return conn.execute("INSERT INTO source_imports(kind,scope,source_ref) VALUES ('foursquare','checkins',?)",
                        (source,)).lastrowid


def import_file(conn, path: Path, *, historical=False):
    return import_bytes(conn, path.read_bytes(), historical=historical)


def import_bytes(conn, data, *, historical=False):
    from . import runs

    try:
        items, _ = _items(json.loads(data))
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        raise ValueError("Expected a Foursquare JSON export") from None
    # Ignore changes to omitted fields, ordering and whitespace. No provider
    # revision clock exists. A backfill can only supply missing IDs or
    # additional historical evidence, never replace a current observation.
    rows = {}
    for item in items:
        row = _record(item)
        if rows.setdefault(row[0], row) != row:
            raise ValueError("Conflicting versions of a check-in in one export")
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    ref = "sha256:" + hashlib.sha256(payload).hexdigest()
    stats = {"read": len(items), "new": 0, "changed": 0}
    if historical:
        ref = "historical:" + ref
        stats["historical"] = 0
    with runs.atomic(conn) as conn:
        if conn.execute("SELECT 1 FROM source_imports WHERE kind='foursquare' AND source_ref=?", (ref,)).fetchone():
            return stats
        new, changed, recovered, _ = _store(conn, rows.values(), _start(conn, ref), archive=True, historical=historical)
        if historical:
            stats["historical"] = recovered
    return {**stats, "new": new, "changed": changed}


def _generation(conn):
    return conn.execute("SELECT checkins FROM import_control").fetchone()[0]


def _begin_page(conn, expected):
    conn.execute("BEGIN IMMEDIATE")
    if _generation(conn) != expected:
        raise ValueError("Another Foursquare import started. Retry after it finishes.")


def coverage(conn):
    """Owner-visible sync details without source IDs or credentials."""
    row = conn.execute("SELECT completed_at,full_at,full_readable,full_reported,latest_reported FROM sync_state "
                       "WHERE provider='foursquare'").fetchone()
    if row is None:
        return None
    completed, scanned, readable, reported, latest = row
    return {"completed_at": completed, "latest_reported": latest, "last_full": {
        "completed_at": scanned, "readable": readable, "reported": reported,
        "reported_but_unavailable": max(0, reported - readable) if reported is not None else None,
    } if scanned else None}


def record_sync(conn, *, full=False, progress=None):
    """Keep identical import and run semantics for the CLI and the owner app."""
    from . import runs

    with runs.run(conn, "sync-foursquare", "foursquare-v1", {"full": full}) as run:
        run.stats = sync(conn, full=full, fetch=page, progress=progress)
        return run.stats


def sync(conn, full=False, fetch=page, progress=None):
    """Scan newest first. Commit complete pages but advance only a completed sync.

    Re-read the whole boundary page. If new check-ins shift the offset during
    a run, a repeated row is harmless and the next run picks up newer records.
    """
    token = access_token()
    # Even a refresh with no new observations can advance the cursor. Claim
    # its generation independently of the first import and release the lock
    # before the network call.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE import_control SET checkins=checkins+1")
        generation = _generation(conn)
        last = conn.execute("SELECT newest_id FROM sync_state WHERE provider='foursquare'").fetchone()
    boundary = last[0] if last and not full else None
    stats = {"pages": 0, "read": 0, "new": 0, "changed": 0}
    seen = {}
    newest = import_id = reported = None
    last_size = 0
    reached_boundary = False
    while True:
        items, total = fetch(token, stats["read"])
        if total is not None:
            reported = total
        # There is no revision time on a check-in. If offset pagination
        # overlaps, page order cannot tell us which version is current.
        rows = []
        for item in items:
            row = _record(item)
            if row[0] not in seen:
                seen[row[0]] = row
                rows.append(row)
            elif seen[row[0]] != row:
                raise ValueError("Conflicting versions of a check-in during Foursquare sync. Retry to resume.")
        if reported is not None and len(seen) > reported:
            raise ValueError("Foursquare reported fewer check-ins than it returned. Retry to resume.")
        if not items:
            if newest is None and reported != 0:
                raise ValueError("Incomplete Foursquare page, retry to resume")
            if reported is not None and len(seen) < reported:
                # The provider can report a larger lifetime count than the
                # readable history. Require both a short page and an empty
                # follow-up. An empty first or middle page is still a failure.
                if not 0 < last_size < PAGE_SIZE:
                    raise ValueError("Incomplete Foursquare page, retry to resume")
                stats["reported_total"] = reported
                stats["reported_but_unavailable"] = reported - len(seen)
            break
        last_size = len(items)
        if not rows:
            raise ValueError("Foursquare pagination repeated a page")
        newest = newest or rows[0][0]
        with conn:
            _begin_page(conn, generation)
            new, changed, _, import_id = _store(conn, rows, import_id)
            generation = _generation(conn)  # Creating a batch also advances the counter.
        stats["pages"] += 1
        stats["read"] += len(items)
        stats["new"] += new
        stats["changed"] += changed
        if progress:
            progress(stats["read"], total)
        reached_boundary = boundary in seen
        if reached_boundary or (reported is not None and len(seen) >= reported):
            break
    with conn:
        _begin_page(conn, generation)
        conn.execute("""INSERT INTO sync_state(provider,newest_id,latest_reported) VALUES ('foursquare',?,?)
                     ON CONFLICT(provider) DO UPDATE SET newest_id=excluded.newest_id,
                     completed_at=excluded.completed_at,latest_reported=excluded.latest_reported""",
                     (newest or "", reported))
        if not reached_boundary:
            conn.execute("UPDATE sync_state SET full_at=completed_at,full_readable=?,full_reported=? "
                         "WHERE provider='foursquare'", (len(seen), reported))
    return stats
