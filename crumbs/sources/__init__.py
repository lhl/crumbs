"""Built-in sources shared by the CLI and the owner inventory.

Each reader accepts a database connection and its parsed options. A source
owns its interpretation of a record, its identity and its transactions.
The inventory exposes only counts and import times, never file references.
"""
import argparse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import sqlite3

from . import readers


def _file(parser):
    parser.add_argument("path", type=Path)


def _photos(parser):
    parser.add_argument("root", type=Path)
    parser.add_argument("--scope", default="")


def _checkins(parser):
    _file(parser)
    parser.add_argument("--historical", action="store_true", help="backfill older observations without replacing current ones")


def _sync(parser):
    parser.add_argument("--full", action="store_true", help="revisit older pages to capture edits")


def _mail(parser):
    _file(parser)
    parser.add_argument("rules", type=Path, help="local JSON list of sender domains and subject phrases")
    parser.add_argument("--dry-run", action="store_true", help="preview counts without saving reservation plans")


def _places(parser):
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--covered-cells", help="CSV of fully covered grid cells (i,j), including empty cells")


def _fetch(parser):
    parser.add_argument("--radius", type=int, default=300)
    parser.add_argument("--limit", type=int, help="fetch at most this many cells")
    parser.add_argument("--dry-run", action="store_true", help="only report how many cells would be fetched")


@dataclass(frozen=True)
class Reader:
    name: str
    help: str
    run: Callable[[sqlite3.Connection, argparse.Namespace], dict | None]
    configure: Callable[[argparse.ArgumentParser], None] = _file
    online: bool = False


@dataclass(frozen=True)
class Source:
    key: str
    title: str
    evidence: str
    records: str  # trusted SQL relation with an optional filter
    kinds: tuple[str, ...]
    commands: tuple[Reader, ...] = ()


SOURCES = (
    Source("photos", "Photos", "Original files, deduplicated by content", "media_items", ("photos", "photo-locations"), (
        Reader("import-photos", "import a photo tree", readers.photos, _photos),
        Reader("relink-photos", "find moved originals by content without adding new photos", readers.relink),
    )),
    Source("videos", "Videos", "Local clips with saved keyframes", "videos", ("videos",), (
        Reader("import-videos", "read local MOV or MP4 files and save a few private keyframes", readers.videos),
    )),
    Source("sam", "SAM 3.1", "Usable inferred regions, one per photo and prompt", "current_regions", ("sam",), (
        Reader("import-sam", "read a saved SAM 3.1 results.jsonl and masks directory", readers.sam),
    )),
    Source("wanderings", "Wanderings", "Recorded GPS points",
           "location_records WHERE source='wanderings'", ("wanderings",), (
        Reader("import-locations", "read a Wanderings GeoJSON export", readers.track),
    )),
    Source("google-timeline", "Google Timeline", "Visit estimates from exported history",
           "timeline_visits", ("google-timeline",), (
        Reader("import-timeline", "read Google Timeline visit estimates from a local JSON export", readers.timeline),
    )),
    Source("device", "Owner device", "Positions posted to the local API",
           "location_records WHERE source='owner-device'", ("device",)),
    Source("foursquare", "Foursquare", "Check-ins, latest version per ID", "checkins", ("foursquare",), (
        Reader("import-foursquare", "read local Foursquare check-in JSON", readers.checkins, _checkins),
        Reader("import-swarm", "backfill a personal Swarm ZIP, folder or check-in JSON file", readers.swarm),
        Reader("sync-foursquare", "read your own Foursquare check-ins", readers.sync, _sync, online=True),
    )),
    Source("tripit", "TripIt", "Active travel plans", "itinerary_events WHERE provider='tripit'", ("tripit",), (
        Reader("import-tripit", "read a local TripIt iCalendar export", readers.tripit),
    )),
    Source("calendar", "Calendar", "Active calendar events", "itinerary_events WHERE provider='calendar'", ("calendar",), (
        Reader("import-calendar", "read single events and private titles from a local iCalendar file", readers.calendar),
    )),
    Source("msgvault", "Booking email", "Active structured reservation plans",
           "itinerary_events WHERE provider='msgvault'", ("msgvault",), (
        Reader("import-msgvault", "read selected structured bookings from a local msgvault database", readers.mail, _mail),
    )),
    Source("flighty", "Flighty", "Flight records, including cancellations", "flights", ("flighty",), (
        Reader("import-flighty", "read a local Flighty flight history CSV", readers.flighty),
    )),
    Source("places", "Place directory", "OSM and Overture lookup records", "places", ("overture", "osm-extract"), (
        Reader("import-places", "read offline OSM .osm/.pbf or Overture Places .parquet files", readers.places, _places),
        Reader("places-fetch", "fetch OSM places with Overpass for uncached food areas, then rebuild candidates",
               readers.fetch, _fetch, online=True),
    )),
)


def register(sub):
    from .files import FORMATS

    sub.add_parser("sources", help="show source counts, latest imports and available readers offline")
    preview = sub.add_parser("import-file", help="preview a structured file, or save a reviewed preview")
    preview.add_argument("source", choices=FORMATS)
    _file(preview)
    preview.add_argument("--confirm", metavar="CODE", help="save this file if it still matches the preview")
    batches = sub.add_parser("imports", help="list retained evidence and event dates by import batch")
    batches.add_argument("source", nargs="?", choices=[s.key for s in SOURCES])
    removal = sub.add_parser("remove-import", help="preview removal of a source batch, or apply a reviewed preview")
    removal.add_argument("id", type=int)
    removal.add_argument("--confirm", metavar="CODE", help="apply the matching preview for this archive and revision")
    for source in SOURCES:
        for cmd in source.commands:
            parser = sub.add_parser(cmd.name, help=("ONLINE: " if cmd.online else "") + cmd.help)
            cmd.configure(parser)
            parser.set_defaults(reader=cmd)


def inventory(conn):
    latest = dict(conn.execute("SELECT kind,max(imported_at) FROM source_imports GROUP BY kind"))
    return [
        {"key": source.key, "title": source.title, "evidence": source.evidence,
         "records": conn.execute(f"SELECT count(*) FROM {source.records}").fetchone()[0],
         "latest_import": max((latest[k] for k in source.kinds if k in latest), default=None),
         "commands": [{"name": cmd.name, "online": cmd.online} for cmd in source.commands]}
        for source in SOURCES
    ]
