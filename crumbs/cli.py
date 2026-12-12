"""Crumbs pipeline CLI: one subcommand per stage (PLAN section 7).

  crumbs init-db
  crumbs import-photos <root> [--scope TEXT]
  crumbs stats
Stages grow here as they are implemented (embed, group, classify, export).
"""

import argparse
from pathlib import Path
from typing import get_args

from . import config, db, labels, sources
from .places import Sector


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="crumbs", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="show active models, coverage, pending work and failures")
    sub.add_parser("check-models", help="exercise configured model endpoints on four generated images and synthetic Ask")
    sub.add_parser("check-documents", help="test the vision endpoint on generated travel and receipt cards")
    p_run = sub.add_parser("run", help="process new photos and refresh stale derived stages")
    p_run.add_argument("root", nargs="?", type=Path, help="optional directory of photos to import first")
    p_run.add_argument("--no-inference", action="store_true", help="rebuild from stored evidence without calling models")
    p_run.add_argument("--workers", type=int, default=4)
    sub.add_parser("init-db", help="create the SQLite schema")
    backup = sub.add_parser("backup", help="create a private, checked database snapshot in a new directory")
    backup.add_argument("directory", nargs="?", type=Path, default=config.DATA_DIR / "backups")
    backup.add_argument("--with-analysis", action="store_true", help="include referenced private analysis JPEGs")
    verify = sub.add_parser("verify-backup", help="recheck a snapshot without opening the active archive")
    verify.add_argument("directory", type=Path)
    restore = sub.add_parser("restore-backup", help="verify a working copy in a new private directory")
    restore.add_argument("directory", type=Path)
    restore.add_argument("destination", type=Path)
    sources.register(sub)
    sub.add_parser("stats", help="row counts per table")
    sub.add_parser("embed", help="DINOv3-embed all imported photos (EMB-01)")
    p_sim = sub.add_parser("similar", help="nearest photos or near-duplicate pairs from embeddings")
    mode = p_sim.add_mutually_exclusive_group()
    mode.add_argument("--threshold", type=float, default=0.98, help="minimum cosine for the pairs report")
    mode.add_argument("--photo", type=int, help="show the 12 closest photos to this media ID")
    sub.add_parser("group", help="deterministic visit/trip grouping (REC-01)")
    p_cls = sub.add_parser("classify", help="classify photos with the configured decision model")
    p_desc = sub.add_parser("describe", help="caption selected photos and infer subject cues using the vision endpoint")
    p_desc.add_argument("photos", metavar="ID", nargs="+", help="one or more photo IDs or 'all' for the entire store")
    p_desc.add_argument("--workers", type=int, default=2)
    p_read = sub.add_parser("read-documents", help="send selected photos to the vision model for private document readings")
    p_read.add_argument("photos", metavar="ID", nargs="+", help="individual photo IDs only")
    p_read.add_argument("--workers", type=int, default=2)
    p_docs = sub.add_parser("documents", help="inspect stored document readings offline")
    p_docs.add_argument("photo", metavar="ID", type=int, nargs="?", help="show private fields for one photo")
    p_eval = sub.add_parser("classify-labeled", help="evaluate the decision model on owner-labeled photos only")
    p_eval.add_argument("--workers", type=int, default=4)
    p_eval.add_argument("--cue", choices=labels.EVIDENCE,
                        help="send only photos with a yes or no answer to this cue instead of category labels")
    p_cls.add_argument("--workers", type=int, default=4)
    p_exp = sub.add_parser("export-spike", help="export private map GeoJSON for offline analysis")
    p_exp.add_argument("--out", default="-")
    p_cand = sub.add_parser("candidates", help="offline: rebuild GPS place candidates from the cached registry (run after group)")
    p_cand.add_argument("--radius", type=int, default=300)
    p_nb = sub.add_parser("nearby", help="search cached places near a coordinate")
    p_nb.add_argument("--lat", type=float, required=True)
    p_nb.add_argument("--lon", type=float, required=True)
    p_nb.add_argument("--radius", type=int, default=500)
    p_nb.add_argument("--kind", default=None)
    p_ps = sub.add_parser("place-search", help="search cached places by name")
    p_ps.add_argument("text")
    for search in (p_nb, p_ps):
        search.add_argument("--sector", choices=get_args(Sector), help="limit results to a place sector")
    sub.add_parser("evaluate-names", help="compare offline name variants against check-ins without changing scores")
    sub.add_parser("evaluate-places", help="compare offline place guesses against check-in references")
    sub.add_parser("evaluate-repeats", help="compare visual and GPS repeat visits against check-in venue IDs")
    sub.add_parser("itinerary", help="show active itinerary events separately from recorded visits")
    p_events = sub.add_parser("events", help="summarize source history or inspect one calendar day")
    p_events.add_argument("day", metavar="YYYY-MM-DD", nargs="?")
    sub.add_parser("lodging", help="summarize overnight evidence and owner answers away from home")
    p_meals = sub.add_parser("meals", help="show tentative meal counts or the evidence on one local day")
    p_meals.add_argument("day", metavar="YYYY-MM-DD", nargs="?")
    p_creds = sub.add_parser("import-foursquare-credentials", help="import the owner token from legacy credentials")
    p_creds.add_argument("path", type=Path)
    p_compare_fsq = sub.add_parser("compare-foursquare", help="compare a Swarm download with local check-ins by ID")
    p_compare_fsq.add_argument("path", type=Path, help="personal ZIP, extracted folder or checkins1.json")
    sub.add_parser("stays", help="derive dwell stays from location history")
    sub.add_parser("tz", help="estimate camera UTC offsets for photos without a recorded one (GPS time/zone, track, neighbors)")
    sub.add_parser("backfill-time", help="re-read capture-time tags from the originals (recorded UTC offset, GPS time, file-name/folder dates)")
    sub.add_parser("verify-photos", help="decode analysis copies and cached previews, hash available originals")
    sub.add_parser("index-live-photos", help="read Live Photo identifiers from verified originals already imported")
    p_runs = sub.add_parser("runs", help="recent stage runs (stage, algorithm, status, stats)")
    p_runs.add_argument("--limit", type=int, default=20)
    p_ext = sub.add_parser("extract", help="read selected evidence photos with the configured vision model")
    p_ext.add_argument("--workers", type=int, default=4)
    p_lab = sub.add_parser("label", help="run the local labeling helper UI (DAT-07)")
    p_lab.add_argument("--port", type=int, default=8765)
    p_lab.add_argument("--host", default="127.0.0.1",
                       help="bind address; a non-loopback bind (e.g. 0.0.0.0 for phone labeling) requires a token, printed in the URL")
    p_api = sub.add_parser("serve", help="local API for the PWA and Muse bridge (reads + review answers)")
    p_api.add_argument("--port", type=int, default=8770)
    p_api.add_argument("--host", default="127.0.0.1",
                       help="bind address; outside localhost requires CRUMBS_API_TOKEN")
    sub.add_parser("score", help="score model output against user labels (DAT-06)")
    p_crops = sub.add_parser("compare-crops", help="call vision on labeled photos, center crops and region crops")
    p_crops.add_argument("--synthetic", action="store_true", help="use only generated images without opening a store")
    p_compare = sub.add_parser("compare-models", help="compare stored decisions on shared owner labels, offline")
    p_compare.add_argument("files", nargs="*", metavar="NAME=FILE", help="optional saved classification JSONL")
    p_regions = sub.add_parser("evaluate-regions", help="estimate additional extraction reads from saved boxes, offline")
    p_regions.add_argument("files", nargs="*", metavar="NAME=FILE", help="optional saved classification JSONL")
    p_rec = sub.add_parser("reconcile", help="evidence-score visits and build the ranked review queue (REC-02)")
    p_rec.add_argument("--budget", type=int, default=50, help="open review questions to keep (highest priority first)")
    p_cal = sub.add_parser("calibrate", help="fit reconcile weights from owner answers (report only unless --apply)")
    cal_action = p_cal.add_mutually_exclusive_group()
    cal_action.add_argument("--apply", action="store_true", help="store the fitted weights and make reconcile use them")
    cal_action.add_argument("--reset", action="store_true", help="go back to the hand-set weights")
    p_ask = sub.add_parser("ask", help="ask the local index a question (AGT v1)")
    p_ask.add_argument("question")
    p_ask.add_argument("--lat", type=float, default=None)
    p_ask.add_argument("--lon", type=float, default=None)
    p_ask.add_argument("--agent", action="store_true", help="let the configured general model plan lookups")
    sub.add_parser("demo", help="build the local demo manifest + sufficiency verdict (DEM-01)")
    sub.add_parser("correlate", help="cross-correlate photo visits with location stays")

    args = ap.parse_args(argv)
    if args.cmd in ("backup", "verify-backup", "restore-backup"):
        import json
        import sqlite3
        from . import backup as snapshots

        try:
            if args.cmd == "verify-backup":
                report = snapshots.verify(args.directory)
            elif args.cmd == "restore-backup":
                report = snapshots.restore(args.directory, args.destination)
            else:
                report = snapshots.create(args.directory, args.with_analysis)
        except (OSError, ValueError, OverflowError, sqlite3.Error, RecursionError):
            if args.cmd == "verify-backup":
                ap.error("Backup verification failed. Keep the original store and check the snapshot files.")
            if args.cmd == "restore-backup":
                ap.error("Restore failed. Verify the backup and choose a new directory outside the snapshot.")
            ap.error("Backup failed. Check the existing database, destination space and any selected analysis files.")
        print(json.dumps(report, indent=2))
        return 0
    if args.cmd == "compare-crops":
        import json
        from contextlib import closing
        from .crop_eval import compare, synthetic

        try:
            if args.synthetic:
                result = synthetic()
            else:
                with closing(db.connect(config.DB_PATH)) as conn:
                    db.init_schema(conn)
                    result = compare(conn)
        except Exception as e:
            ap.error(f"Crop comparison failed ({type(e).__name__}). Check vision settings and image tools.")
        print(json.dumps(result, indent=2))
        return int(result["failed"] > 0 or result["unavailable"] > 0)
    if args.cmd == "import-foursquare-credentials":
        from .foursquare import import_credentials

        try:
            added = import_credentials(args.path)
        except (ImportError, OSError, UnicodeError):
            ap.error("Could not read credentials or safely open the checkout .env on this system")
        except ValueError as e:
            ap.error(str(e))
        print("Foursquare user token imported" if added else "Foursquare user token already present")
        return 0
    if args.cmd == "check-documents":
        import json
        from .document_check import check as check_documents

        try:
            report = check_documents()
        except Exception as e:
            ap.error(f"Document check failed ({type(e).__name__}). Check vision settings and image tools.")
        print(json.dumps(report, indent=2))
        return int(not report["ready"])
    if args.cmd == "check-models":
        import json
        from .model_check import check

        try:
            report = check()
        except Exception as e:
            # A provider exception can include a URL, request or response body.
            ap.error(f"Model check failed ({type(e).__name__}). Check endpoint settings and image tools.")
        print(json.dumps(report, indent=2))
        return int(not report["ready"])
    if args.cmd == "serve":
        from .api import serve as api_serve

        print(f"Starting Crumbs API at http://{args.host}:{args.port}/v1/ (Ctrl-C to stop)")
        try:
            api_serve(host=args.host, port=args.port)
        except ValueError as e:
            ap.error(str(e))
        return 0

    try:
        conn = db.connect(config.DB_PATH)
        db.init_schema(conn)
    except ValueError as e:
        ap.error(str(e))

    if args.cmd == "sources":
        import json

        print(json.dumps(sources.inventory(conn), indent=2))
        return 0
    if args.cmd == "compare-foursquare":
        import json
        from . import swarm

        try:
            download = swarm.read(args.path.expanduser())
        except (OSError, UnicodeError, OverflowError, RecursionError):
            ap.error("Could not open the Swarm download.")
        except ValueError as exc:
            ap.error(str(exc))
        with conn:
            conn.execute("BEGIN")
            print(json.dumps(swarm.compare(conn, download), indent=2))
        return 0
    if args.cmd == "import-file":
        import json
        from .sources import files

        try:
            report = files.import_file(conn, args.source, args.path.expanduser().read_bytes(), args.confirm)
        except files.StalePreview as e:
            ap.error(str(e))
        except (OSError, ValueError, TypeError, RecursionError, OverflowError):
            ap.error("Could not import this file. Check the selected format and file contents.")
        print(json.dumps(report, indent=2))
        return 0
    if args.cmd == "imports":
        import json
        from .sources import ledger

        print(json.dumps(ledger.read(conn, args.source, limit=None)["items"], indent=2))
        return 0
    if args.cmd == "remove-import":
        import json
        from .sources import removal

        try:
            report = removal.remove(conn, args.id, args.confirm)
        except ValueError as e:
            ap.error(str(e))
        print(json.dumps(report, indent=2))
        return 0
    if hasattr(args, "reader"):
        try:
            stats = args.reader.run(conn, args)
        except (OSError, UnicodeError, OverflowError, RecursionError):
            ap.error(f"{args.cmd} failed. Check the input and required tools.")
        except ValueError as e:
            ap.error(str(e))
        if stats is not None:
            print("import:" if args.cmd == "import-photos" else args.cmd + ":", stats)
            return int(bool(stats.get("analysis_failed")))
        return 0

    if args.cmd in ("run", "status"):
        import json

        from . import pipeline

        try:
            result = pipeline.status(conn) if args.cmd == "status" else pipeline.run(conn, args.root, args.workers, not args.no_inference)
        except (ValueError, ImportError, OSError) as e:
            ap.error(str(e))
        print(json.dumps(result, indent=2))
    elif args.cmd == "init-db":
        from .migrations import version

        print(f"schema ready at {config.DB_PATH} (schema version {version(conn)})")
    elif args.cmd == "embed":
        from .embed import embed_all

        print("embed:", embed_all(conn))
    elif args.cmd == "similar":
        import json
        from .embed import similar_photos, similarity_report

        try:
            if args.photo is not None:
                print(json.dumps(similar_photos(conn, args.photo), indent=2))
                return 0
            report = similarity_report(conn, args.threshold, pair_limit=25)
        except (LookupError, ValueError, OverflowError) as e:
            ap.error(str(e))
        pairs = report.pop("pairs")
        count = report.pop("pair_count")
        print("similar:", report, f"| {count} pairs")
        for a, b, s in pairs[:25]:
            print(f"  media {a} ~ {b}  cos={s}")
    elif args.cmd == "meals":
        import json
        from .meals import report

        try:
            print(json.dumps(report(conn, args.day), ensure_ascii=False, indent=2))
        except ValueError:
            ap.error("Expected a date in YYYY-MM-DD format and valid stored evidence")
    elif args.cmd == "group":
        from .group import group_all

        print("group:", group_all(conn))
    elif args.cmd in ("read-documents", "documents"):
        import json
        from . import documents

        try:
            result = (documents.read(conn, args.photos, args.workers) if args.cmd == "read-documents"
                      else documents.report(conn, args.photo))
        except (ValueError, LookupError) as e:
            ap.error(str(e))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.cmd == "describe":
        import json
        from .descriptions import describe

        try:
            result = describe(conn, args.photos, args.workers)
        except ValueError as e:
            ap.error(str(e))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.cmd in ("classify", "classify-labeled"):
        from .classify import classify_all

        try:
            stats = classify_all(conn, workers=args.workers, labeled_only=args.cmd == "classify-labeled",
                                 cue=getattr(args, "cue", None))
        except ValueError as e:
            ap.error(str(e))
        print(args.cmd, stats)
        return int(stats["failed"] > 0)
    elif args.cmd == "export-spike":
        import json

        from .export_spike import export_geojson

        data = export_geojson(conn)
        text = json.dumps(data, ensure_ascii=False)
        if args.out == "-":
            print(text)
        else:
            Path(args.out).write_text(text)
            print(f"wrote {args.out}: {len(data['features'])} features, "
                  f"{len(data['visits'])} visits, {len(data['trips'])} trips")
    elif args.cmd == "events":
        import json
        from .events import calendar, on_day

        try:
            result = on_day(conn, args.day) if args.day else calendar(conn)
        except ValueError:
            ap.error("Expected a day in YYYY-MM-DD format.")
        result.pop("days", None)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.cmd == "itinerary":
        import json
        from .itinerary import events

        print(json.dumps(events(conn), indent=2, ensure_ascii=False))
    elif args.cmd == "lodging":
        import json
        from .lodging import evidence

        report = evidence(conn)
        print(json.dumps({"has_home": report["has_home"], "overnights": len(report["nights"]),
                          "other_trip_checkins": len(report["other_checkins"]),
                          "confirmed": sum(n["review"]["decision"] == "stay" for n in report["nights"]),
                          "dismissed": sum(n["review"]["decision"] == "dismiss" for n in report["nights"]),
                          "nights_with": {key: sum(bool(n[key]) for n in report["nights"])
                                          for key in ("trip_id", "checkins", "photos", "plans", "nearby")}}, indent=2))
    elif args.cmd == "candidates":
        from .places import build_candidates

        print("candidates:", build_candidates(conn, radius_m=args.radius))
    elif args.cmd == "nearby":
        from .places import nearby

        for p in nearby(conn, args.lat, args.lon, args.radius, args.kind, sector=args.sector):
            print(f"{p['distance_m']:7.0f} m  {p['sector']:10} {p['kind'] or '?':10} {p['name']}  "
                  f"({p['lat']:.5f}, {p['lon']:.5f}) [{p['source']}]")
    elif args.cmd == "place-search":
        from .places import search_name

        for p in search_name(conn, args.text, args.sector):
            print(f"{p['sector']:10} {p['kind'] or '?':10} {p['name']}  "
                  f"({p['lat']:.5f}, {p['lon']:.5f}) [{p['source']}]")
    elif args.cmd == "evaluate-names":
        import json
        from .venue_names import evaluate

        try:
            print(json.dumps(evaluate(conn), indent=2))
        except ValueError as e:
            ap.error(str(e))
    elif args.cmd == "evaluate-repeats":
        import json
        from .repeats import evaluate

        print(json.dumps(evaluate(conn), indent=2))
    elif args.cmd == "evaluate-places":
        import json

        from .checkins import evaluate

        print(json.dumps(evaluate(conn), indent=2))
    elif args.cmd == "stays":
        from .locations import derive_stays

        print("stays:", derive_stays(conn))
    elif args.cmd == "tz":
        from . import runs, tz

        with runs.run(conn, "tz", tz.ALGO) as r:
            r.stats = tz.estimate(conn)
        print("tz:", r.stats)
    elif args.cmd == "verify-photos":
        import json
        from .photo_check import verify

        report = verify(conn)
        print(json.dumps(report, indent=2))
        return int(report["issues"] > 0)
    elif args.cmd == "backfill-time":
        from .importer import backfill_time

        print("backfill-time:", backfill_time(conn))
    elif args.cmd == "index-live-photos":
        import json
        from .importer import index_live_photos

        print(json.dumps(index_live_photos(conn), indent=2))
    elif args.cmd == "runs":
        from .runs import recent

        for r in reversed(recent(conn, args.limit)):
            print(f"#{r['id']:<5} {r['started_at']}  {r['stage']:<11} {r['status']:<7} {r['created_by']}")
            print(f"       {r['error'] or r['stats_json']}")
    elif args.cmd == "extract":
        from .extract import extract_all

        try:
            stats = extract_all(conn, workers=args.workers)
        except ValueError as e:
            ap.error(str(e))
        print("extract:", stats)
        return 1 if stats["failed"] or stats["unattempted"] else 0
    elif args.cmd == "label":
        from .label_server import label_token, serve

        token = label_token(args.host)
        suffix = f"?token={token}" if token else ""
        print(f"labeler at http://{args.host}:{args.port}/{suffix} (Ctrl-C to stop)")
        if token:
            print("token required: open that exact URL once per device (it sets a cookie)")
        serve(host=args.host, port=args.port, token=token)
    elif args.cmd in ("compare-models", "evaluate-regions"):
        import json
        from .region_eval import evaluate
        from .score import compare_models

        try:
            compare = compare_models if args.cmd == "compare-models" else evaluate
            print(json.dumps(compare(conn, args.files), indent=2, ensure_ascii=False))
        except (OSError, ValueError) as e:
            ap.error(str(e))
    elif args.cmd == "score":
        import json as _json

        from .score import score_all

        print(_json.dumps(score_all(conn), indent=2, ensure_ascii=False))
    elif args.cmd == "reconcile":
        from .reconcile import reconcile_all

        print("reconcile:", reconcile_all(conn, budget=args.budget))
    elif args.cmd == "calibrate":
        from . import calibrate

        if args.reset:
            calibrate.reset(conn)
            print("calibrate: hand-set weights active")
        else:
            with conn:
                conn.execute("BEGIN IMMEDIATE" if args.apply else "BEGIN")
                report = calibrate.fit(conn)
                print("calibrate:", report)
                if args.apply:
                    if not report["ready"]:
                        return 1
                    print("calibrate: applied weight set", calibrate.apply(conn, report), "- rerun `crumbs reconcile`")
    elif args.cmd == "ask":
        if args.agent:
            from .agent import run_agent

            result = run_agent(conn, args.question, lat=args.lat, lon=args.lon)
        else:
            from .ask import ask

            result = ask(conn, args.question, lat=args.lat, lon=args.lon)
        print(result["answer"])
        if args.agent:
            import json as _jsonlib

            from .ask import _card_line

            for card in result.get("results", []):
                print(_card_line(card))
            a = result.get("agent", {})
            for step in a.get("trace", []):
                if step["step"] == "tool":
                    print(f"  tool {step['tool']}({_jsonlib.dumps(step['args'], ensure_ascii=False)}) -> "
                          f"{step.get('error') or step.get('found')}")
            print("[agent:", {k: a.get(k) for k in ("used", "latency_s", "grounding", "error") if a.get(k) is not None}, "]")
        print("[evidence:", result["evidence"], "| status:", result["status"] + "]")
    elif args.cmd == "demo":
        from .demo import build_demo_manifest

        out = build_demo_manifest(conn)
        print("verdict:", out["verdict"])
        print("manifest written to data/demo/manifest.json (local only)")
    elif args.cmd == "correlate":
        from .locations import correlate

        print("correlate:", correlate(conn))
    elif args.cmd == "stats":
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            (n,) = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()
            print(f"{name:18} {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
