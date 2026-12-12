"""Source reader adapters and management of import batches."""
import json
from pathlib import Path

from .. import sources


def register(add):
    from ..sources.files import FORMATS

    add("sources", inventory, "show source counts, latest imports and available readers offline")
    preview = add("import-file", import_file, "preview a structured file, or save a reviewed preview")
    preview.add_argument("source", choices=FORMATS)
    preview.add_argument("path", type=Path)
    preview.add_argument("--confirm", metavar="CODE", help="save this file if it still matches the preview")
    batches = add("imports", imports, "list retained evidence and event dates by import batch")
    batches.add_argument("source", nargs="?", choices=[s.key for s in sources.SOURCES])
    removal = add("remove-import", remove_import, "preview removal of a source batch, or apply a reviewed preview")
    removal.add_argument("id", type=int)
    removal.add_argument("--confirm", metavar="CODE", help="apply the matching preview for this archive and revision")
    for source in sources.SOURCES:
        for cmd in source.commands:
            parser = add(cmd.name, read, ("ONLINE: " if cmd.online else "") + cmd.help)
            cmd.configure(parser)
            parser.set_defaults(reader=cmd)
    creds = add("import-foursquare-credentials", credentials, "import the owner token from legacy credentials", store=False)
    creds.add_argument("path", type=Path)
    compare = add("compare-foursquare", compare_foursquare, "compare a Swarm download with local check-ins by ID")
    compare.add_argument("path", type=Path, help="personal ZIP, extracted folder or checkins1.json")
    region = add("slice-places", slice_places, "filter local Overture Places files around photos and stops")
    region.add_argument("directory", type=Path, help="private output directory for one release")
    region.add_argument("paths", type=Path, nargs="+", help="local Places .parquet files")


def slice_places(conn, args):
    from .. import place_slice

    try:
        import duckdb
    except ImportError:
        raise ValueError("Install offline place readers with pip install -e '.[places]'") from None
    try:
        stats = place_slice.slice_places(conn, args.directory, args.paths)
    except duckdb.Error:
        raise ValueError("Could not slice Overture Places files. Check format and free space.") from None
    print(json.dumps(stats, indent=2))


def inventory(conn, args):
    print(json.dumps(sources.inventory(conn), indent=2))


def read(conn, args):
    try:
        stats = args.reader.run(conn, args)
    except (OSError, UnicodeError, OverflowError, RecursionError):
        raise ValueError(f"{args.cmd} failed. Check the input and required tools.") from None
    if stats is not None:
        print("import:" if args.cmd == "import-photos" else args.cmd + ":", stats)
        return int(bool(stats.get("analysis_failed")))
    return 0


def import_file(conn, args):
    from ..sources import files

    try:
        report = files.import_file(conn, args.source, args.path.expanduser().read_bytes(), args.confirm)
    except files.StalePreview as e:
        raise ValueError(str(e)) from None
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("Could not import this file. Check the selected format and file contents.") from None
    print(json.dumps(report, indent=2))


def imports(conn, args):
    from ..sources import ledger

    print(json.dumps(ledger.read(conn, args.source, limit=None)["items"], indent=2))


def remove_import(conn, args):
    from ..sources import removal

    report = removal.remove(conn, args.id, args.confirm)
    print(json.dumps(report, indent=2))


def credentials(_conn, args):
    from ..foursquare import import_credentials

    try:
        added = import_credentials(args.path)
    except (ImportError, OSError, UnicodeError):
        raise ValueError("Could not read credentials or safely open the checkout .env on this system") from None
    print("Foursquare user token imported" if added else "Foursquare user token already present")


def compare_foursquare(conn, args):
    from .. import swarm

    try:
        download = swarm.read(args.path.expanduser())
    except (OSError, UnicodeError, OverflowError, RecursionError):
        raise ValueError("Could not open the Swarm download.") from None
    with conn:
        conn.execute("BEGIN")
        print(json.dumps(swarm.compare(conn, download), indent=2))
