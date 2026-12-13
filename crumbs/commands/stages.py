"""Offline pipeline stages and evidence checks."""
import json
from pathlib import Path

from .. import group, pipeline

STAGE_HELP = {
    "tz": "estimate camera offsets from photo metadata, GPS tracks, neighbors and check-ins",
    "group": "rebuild photo stops and trips together",
    "trips": "rebuild home periods and trips from the existing stops",
    "moments": "derive photo moments inside the existing stops",
    "stays": "derive dwell stays from location history",
    "segments": "rebuild trip segments using existing trips and stays",
    "correlate": "correlate photo stops with location stays",
    "place-links": "compare check-in venue identities to offline places",
    "candidates": "rebuild place candidates from the cached directory",
    "reconcile": "score evidence for each stop and build the ranked review queue",
}


def register(add):
    run = add("run", process, "process new photos and refresh stale derived stages")
    run.add_argument("root", nargs="?", type=Path, help="optional directory of photos to import first")
    run.add_argument("--no-inference", action="store_true", help="rebuild from stored evidence without calling models")
    run.add_argument("--workers", type=int, default=4)
    for stage in pipeline.stages():
        command = add(stage.name, standalone, STAGE_HELP[stage.name])
        command.set_defaults(stage=stage)
        if stage.name == "candidates":
            command.add_argument("--radius", type=int, default=300)
        if stage.name == "reconcile":
            command.add_argument("--budget", type=int, default=50,
                                 help="open review questions to keep (highest priority first)")
    add("verify-photos", verify_photos, "decode analysis copies and cached previews, hash available originals")
    add("index-live-photos", index_live_photos, "read Live Photo identifiers from verified originals already imported")
    add("backfill-time", backfill_time, "re-read capture times from original metadata and filenames")
    add("evaluate-names", evaluate_names, "compare offline name variants against check-ins without changing scores")
    add("evaluate-places", evaluate_places, "compare offline place guesses against check-in references")
    add("evaluate-repeats", evaluate_repeats, "compare visual and GPS repeat visits against check-in venue IDs")
    add("evaluate-history", evaluate_history, "test earlier Foursquare check-ins as clues to later photo stops")
    add("evaluate-directory", evaluate_directory, "measure offline place coverage by sector against check-ins")
    cal = add("calibrate", calibrate, "fit reconcile weights from owner answers (report only unless --apply)")
    action = cal.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="store the fitted weights and make reconcile use them")
    action.add_argument("--reset", action="store_true", help="go back to the hand-set weights")


def process(conn, args):
    try:
        report = pipeline.run(conn, args.root, args.workers, not args.no_inference)
    except ImportError as exc:
        raise ValueError("Check the installed dependencies for the requested stages.") from exc
    print(json.dumps(report, indent=2))


def standalone(conn, args):
    # One requested action only. The original group command publishes stops
    # and trips in one transaction, while incremental runs track them separately.
    if args.cmd == "group":
        result = group.group_all(conn)
    elif args.cmd == "candidates":
        result = args.stage.action(conn, radius_m=args.radius)
    elif args.cmd == "reconcile":
        result = args.stage.action(conn, budget=args.budget)
    else:
        result = args.stage.action(conn)
    print(json.dumps(result, indent=2))


def evaluate_names(conn, args):
    from ..venue_names import evaluate

    print(json.dumps(evaluate(conn), indent=2))


def verify_photos(conn, args):
    from ..photo_check import verify

    report = verify(conn)
    print(json.dumps(report, indent=2))
    return int(report["issues"] > 0)


def index_live_photos(conn, args):
    from ..importer import index_live_photos

    print(json.dumps(index_live_photos(conn), indent=2))


def backfill_time(conn, args):
    from ..importer import backfill_time

    print(json.dumps(backfill_time(conn), indent=2))


def evaluate_places(conn, args):
    from ..checkins import evaluate

    print(json.dumps(evaluate(conn), indent=2))


def evaluate_repeats(conn, args):
    from ..repeats import evaluate

    print(json.dumps(evaluate(conn), indent=2))


def evaluate_history(conn, args):
    from ..venue_history import evaluate

    print(json.dumps(evaluate(conn), indent=2))


def evaluate_directory(conn, args):
    from ..directory import evaluate

    print(json.dumps(evaluate(conn), indent=2))


def calibrate(conn, args):
    from .. import calibrate, reconcile

    if args.reset:
        calibrate.reset(conn)
        report = {"status": "reset", "active": "hand", "next": "crumbs reconcile"}
    else:
        with conn:
            conn.execute("BEGIN IMMEDIATE" if args.apply else "BEGIN")
            report = calibrate.fit(conn)
            if args.apply and report["ready"]:
                set_id = calibrate.apply(conn, report)
                report.update(status="applied", active=f"set{set_id}", next="crumbs reconcile")
            else:
                report["active"] = reconcile.active_weights(conn)[1]
    print(json.dumps(report, indent=2))
    return int(args.apply and report["status"] == "insufficient")
