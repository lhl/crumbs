"""Read Foursquare personal downloads without extracting their unrelated files."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
import stat
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile
import zlib

from . import foursquare, runs

_PART = re.compile(r"checkins([1-9][0-9]{0,5})\.json", re.IGNORECASE | re.ASCII)
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?")
MAX_PART = 32 * 1024 * 1024
MAX_TOTAL = 128 * 1024 * 1024


class Record(NamedTuple):
    external_id: str
    checked_utc: str
    offset_min: int | None
    venue_id: str | None
    venue_name: str | None
    # These describe the check-in, not the location of the venue.
    latitude: float | None
    longitude: float | None
    accuracy_m: float | None


@dataclass
class Download:
    parts: int
    read: int
    records: dict[str, Record]


def _record(item) -> Record:
    if not isinstance(item, dict) or not foursquare._text(item.get("id")):
        raise ValueError("Missing Swarm check-in ID")
    stamp = item.get("createdAt")
    if not isinstance(stamp, str) or not _STAMP.fullmatch(stamp):
        raise ValueError("Expected a UTC timestamp in a personal Swarm download")
    try:
        datetime.fromisoformat(stamp)
    except ValueError:
        raise ValueError("Invalid Swarm check-in date") from None
    offset = item.get("timeZoneOffset")
    if offset is not None and (type(offset) is not int or abs(offset) > 840):
        raise ValueError("Invalid Swarm UTC offset")
    venue = item.get("venue")
    if venue is None:
        venue = {}
    if not isinstance(venue, dict):
        raise ValueError("Invalid Swarm venue")
    lat, lon, accuracy = item.get("lat"), item.get("lng"), item.get("hacc")
    for value, limit in ((lat, 90), (lon, 180)):
        if value is not None and (type(value) not in (int, float) or not -limit <= value <= limit):
            raise ValueError("Invalid Swarm coordinates")
    if accuracy is not None and (type(accuracy) not in (int, float) or accuracy < 0 or not math.isfinite(accuracy)):
        raise ValueError("Invalid Swarm accuracy")
    if lat is None or lon is None or (lat, lon) == (0, 0):
        lat = lon = accuracy = None
    return Record(item["id"], stamp, offset, foursquare._text(venue.get("id")), foursquare._text(venue.get("name")),
                  float(lat) if lat is not None else None, float(lon) if lon is not None else None,
                  float(accuracy) if accuracy is not None else None)


def _parts(entries):
    if not entries:
        raise ValueError("No numbered check-in files found in the Swarm download")
    if sorted(entries) != list(range(1, len(entries) + 1)):
        raise ValueError("Missing or duplicate numbered Swarm check-in files")
    return (entries[i] for i in sorted(entries))


def _zip(source):
    with ZipFile(source) as archive:
        entries = {}
        folder = None
        for entry in archive.infolist():
            *folders, name = entry.filename.split("/")
            match = _PART.fullmatch(name)
            if not match or "__MACOSX" in folders:
                continue
            if (any(d in ("", ".", "..") or "\\" in d for d in folders) or
                    stat.S_ISLNK(entry.external_attr >> 16) or entry.flag_bits & 1):
                raise ValueError("Expected ordinary unencrypted Swarm check-in files")
            number = int(match[1])
            if number in entries or (folder is not None and folders != folder):
                raise ValueError("Choose one Swarm download with unique numbered check-in files")
            entries[number] = entry
            folder = folders
        for entry in _parts(entries):
            if entry.file_size > MAX_PART:
                raise ValueError("Swarm check-in file exceeds the size limit")
            with archive.open(entry) as handle:
                yield handle.read(MAX_PART + 1)


def _sources(source: Path | bytes):
    if isinstance(source, bytes):
        if source.startswith(b"PK"):
            yield from _zip(BytesIO(source))
        else:
            yield source
    elif source.is_dir():
        entries = {}
        for path in source.iterdir():
            match = _PART.fullmatch(path.name)
            if not match:
                continue
            number = int(match[1])
            if number in entries or path.is_symlink() or not path.is_file():
                raise ValueError("Expected unique regular Swarm check-in files")
            entries[number] = path
        for path in _parts(entries):
            with path.open("rb") as handle:
                yield handle.read(MAX_PART + 1)
    elif source.is_file():
        with source.open("rb") as handle:
            head = handle.read(2)
            handle.seek(0)
            if head == b"PK":
                yield from _zip(handle)
            else:
                yield handle.read(MAX_PART + 1)
    else:
        raise ValueError("Choose a Swarm ZIP, extracted folder or check-in JSON file")


def read(source: Path | bytes) -> Download:
    result = Download(0, 0, {})
    size = 0
    try:
        for part in _sources(source):
            size += len(part)
            if len(part) > MAX_PART or size > MAX_TOTAL:
                raise ValueError("Swarm check-in files exceed the size limit")
            data = json.loads(part)
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise ValueError("Expected a Swarm personal download with a list of items")
            count = data.get("count")
            if count is not None and (type(count) is not int or count < 0):
                raise ValueError("Invalid Swarm check-in count")
            result.parts += 1
            result.read += len(data["items"])
            for item in data["items"]:
                record = _record(item)
                if result.records.setdefault(record.external_id, record) != record:
                    raise ValueError("Conflicting check-ins for the same ID in the Swarm download")
    except (BadZipFile, NotImplementedError, RuntimeError, EOFError, zlib.error, json.JSONDecodeError,
            OverflowError, UnicodeError):
        raise ValueError("Could not read the Swarm ZIP or check-in JSON") from None
    return result


def compare(conn, download: Download) -> dict:
    """Compare current observations by ID and use the API's whole-second clock resolution."""
    records = download.records
    current = {r[0]: r for r in conn.execute(
        "SELECT external_id,checked_utc,offset_min,venue_id,venue_name FROM checkins WHERE provider='foursquare'")}
    shared = records.keys() & current.keys()
    pairs = [(records[key], current[key]) for key in shared]
    return {
        "parts": download.parts, "read": download.read, "distinct": len(records),
        "duplicates": download.read - len(records), "local": len(current), "shared": len(shared),
        "missing_locally": len(records) - len(shared), "only_local": len(current) - len(shared),
        "without_venue": sum(r.venue_id is None for r in records.values()),
        "without_offset": sum(r.offset_min is None for r in records.values()),
        "with_position": sum(r.latitude is not None for r in records.values()),
        "shared_differences": {
            "utc_second": sum(r.checked_utc[:19] != old[1][:19] for r, old in pairs),
            "offset": sum(r.offset_min != old[2] for r, old in pairs),
            "venue_id": sum(r.venue_id != old[3] for r, old in pairs),
            "venue_name": sum(r.venue_name != old[4] for r, old in pairs),
        },
        "sync": foursquare.coverage(conn),
    }


def import_download(conn, source: Path | bytes) -> dict:
    """Add missing IDs, keeping independent snapshots for check-ins already known."""
    download = read(source)
    versions = {sha256(json.dumps(row, separators=(",", ":")).encode()).hexdigest(): row
                for row in download.records.values()}
    batch = sha256("".join(sorted(versions)).encode()).hexdigest()
    stats = {"parts": download.parts, "read": download.read, "distinct": len(versions),
             "new": 0, "historical": 0, "positions": 0}
    with runs.atomic(conn) as txn:
        batch_id = None
        for digest, row in versions.items():
            known = txn.execute("""SELECT 1 FROM checkin_observations WHERE provider='foursquare'
                                   AND external_id=? AND historical=0 LIMIT 1""", (row.external_id,)).fetchone()
            # After the active source was withdrawn an old copy can remain
            # historical. An explicit reimport may backfill the missing ID.
            if known and txn.execute("SELECT 1 FROM swarm_details WHERE version_hash=?", (digest,)).fetchone():
                continue
            if batch_id is None:
                batch_id = foursquare._start(txn, "swarm:sha256:" + batch)
            # Use the API's whole-second precision on the common timeline.
            # SQLite can round fractional seconds across midnight.
            observation = txn.execute("""
                INSERT INTO checkin_observations
                (provider,external_id,checked_utc,offset_min,venue_id,venue_name,import_id,historical)
                VALUES ('foursquare',?,?,?,?,?,?,?)""",
                (row.external_id, row.checked_utc[:19], row.offset_min, row.venue_id, row.venue_name,
                 batch_id, bool(known)))
            txn.execute("""INSERT INTO swarm_details(observation_id,version_hash,precise_utc,lat,lon,accuracy_m)
                           VALUES (?,?,?,?,?,?)""",
                        (observation.lastrowid, digest, row.checked_utc, row.latitude, row.longitude, row.accuracy_m))
            stats["historical" if known else "new"] += 1
            stats["positions"] += int(row.latitude is not None)
    return stats
