"""CLI adapters. Import optional libraries only when their reader is run."""
import sys


def photos(conn, args):
    from ..importer import import_photos

    root = args.root.expanduser()
    return import_photos(conn, root, args.scope or f"photos from {root.name}")


def relink(conn, args):
    from ..originals import relink as scan

    return scan(conn, *args.paths)


def videos(conn, args):
    from ..videos import import_videos

    return import_videos(conn, args.path)


def sam(conn, args):
    from .. import regions

    return regions.import_sam(conn, args.path.expanduser())


def track(conn, args):
    from ..locations import import_wanderings

    return import_wanderings(conn, args.path)


def timeline(conn, args):
    from ..google_timeline import import_bytes

    return import_bytes(conn, args.path.expanduser().read_bytes())


def tripit(conn, args):
    from ..itinerary import import_tripit

    return import_tripit(conn, args.path.expanduser())


def calendar(conn, args):
    from ..itinerary import import_calendar

    return import_calendar(conn, args.path.expanduser())


def mail(conn, args):
    from ..msgvault import import_mail

    return import_mail(conn, args.path, args.rules, dry_run=args.dry_run)


def flighty(conn, args):
    from ..flighty import import_flighty

    return import_flighty(conn, args.path.expanduser())


def checkins(conn, args):
    from ..foursquare import import_file

    return import_file(conn, args.path.expanduser(), historical=args.historical)


def swarm(conn, args):
    from ..swarm import import_download

    return import_download(conn, args.path.expanduser())


def sync(conn, args):
    from .. import foursquare

    def progress(count, total):
        print(f"Read {count} of {total if total is not None else 'unknown'} check-ins", file=sys.stderr, flush=True)

    return foursquare.record_sync(conn, full=args.full, progress=progress)


def places(conn, args):
    from ..place_import import import_places

    try:
        return import_places(conn, args.paths, args.covered_cells)
    except ImportError:
        raise ValueError("Install offline place readers with pip install -e '.[places]'") from None
    except Exception as exc:
        # Decoder errors can include local paths or excerpts of the input.
        raise ValueError(f"Cannot read the place files or coverage manifest ({type(exc).__name__})") from None


def fetch(conn, args):
    from ..places import build_candidates, fetch_places, needed_cells

    if args.radius <= 0 or (args.limit is not None and args.limit < 0):
        raise ValueError("Expected a positive radius and a non-negative limit")
    need, missing = needed_cells(conn, args.radius)
    n = len(missing) if args.limit is None else min(len(missing), args.limit)
    print(f"places-fetch: {len(need)} cells around food visits, {len(need) - len(missing)} cached, "
          f"{len(missing)} not yet fetched")
    if args.dry_run or not n:
        return
    print(f"contacting OpenStreetMap Overpass for {n} cell bounding boxes (areas only, no photos or history)")
    print("places-fetch:", fetch_places(conn, radius_m=args.radius, limit=args.limit))
    print("candidates:", build_candidates(conn, radius_m=args.radius))
