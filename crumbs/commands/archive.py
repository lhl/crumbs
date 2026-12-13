"""Archive maintenance, backups and local servers."""
import json
from pathlib import Path

from .. import config


def register(add):
    add("init-db", initialize, "create the SQLite schema")
    add("status", status, "show active models, coverage, pending work and failures")
    add("stats", stats, "row counts per table")
    history = add("runs", runs, "recent stage runs (stage, algorithm, status, stats)")
    history.add_argument("--limit", type=int, default=20)
    space = add("storage", storage, "estimate backup space without copying anything or migrating the store", store=False)
    space.add_argument("directory", nargs="?", type=Path, default=config.DATA_DIR / "backups")
    backup = add("backup", snapshot, "create a private, checked database snapshot in a new directory", store=False)
    backup.add_argument("directory", nargs="?", type=Path, default=config.DATA_DIR / "backups")
    backup.add_argument("--with-analysis", action="store_true", help="include referenced private analysis JPEGs")
    verify = add("verify-backup", snapshot, "recheck a snapshot without opening the active archive", store=False)
    verify.add_argument("directory", type=Path)
    restore = add("restore-backup", snapshot, "verify a working copy in a new private directory", store=False)
    restore.add_argument("directory", type=Path)
    restore.add_argument("destination", type=Path)
    restore.add_argument("--analysis-from", type=Path, metavar="SNAPSHOT",
                         help="pair a database-only backup with a snapshot of the same analysis images")
    api = add("serve", serve, "local API for the web app and Muse bridge", store=False)
    api.add_argument("--port", type=int, default=8770)
    api.add_argument("--host", default="127.0.0.1", help="bind address outside localhost requires CRUMBS_API_TOKEN")
    lab = add("label", label, "run the local labeling helper", store=False)
    lab.add_argument("--port", type=int, default=8765)
    lab.add_argument("--host", default="127.0.0.1",
                     help="non-loopback binds require a token printed in the startup URL")


def status(conn, args):
    from ..pipeline import status as report

    # Keep the two batch estimates consistent if a worker commits during the read.
    conn.execute("SAVEPOINT status_read")
    try:
        result = report(conn)
    finally:
        conn.execute("RELEASE status_read")
    print(json.dumps(result, indent=2))


def initialize(conn, args):
    from ..migrations import version

    print(f"schema ready at {config.DB_PATH} (schema version {version(conn)})")


def stats(conn, args):
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ):
        (n,) = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()
        print(f"{name:18} {n}")


def runs(conn, args):
    from ..runs import recent

    for r in reversed(recent(conn, args.limit)):
        print(f"#{r['id']:<5} {r['started_at']}  {r['stage']:<11} {r['status']:<7} {r['created_by']}")
        print(f"       {r['error'] or r['stats_json']}")


def storage(_conn, args):
    from ..backup import estimate

    print(json.dumps(estimate(args.directory), indent=2))


def snapshot(_conn, args):
    import sqlite3
    from .. import backup as snapshots

    try:
        if args.cmd == "verify-backup":
            report = snapshots.verify(args.directory)
        elif args.cmd == "restore-backup":
            report = snapshots.restore(args.directory, args.destination, analysis_from=args.analysis_from)
        else:
            report = snapshots.create(args.directory, args.with_analysis)
    except snapshots.InsufficientSpace:
        raise
    except (OSError, ValueError, OverflowError, sqlite3.Error, RecursionError):
        if args.cmd == "verify-backup":
            raise ValueError("Backup verification failed. Keep the original store and check the snapshot files.") from None
        if args.cmd == "restore-backup":
            if args.analysis_from is not None:
                raise ValueError("Restore failed. Check the database-only backup, matching image snapshot "
                                 "and new directory outside both snapshots.") from None
            raise ValueError("Restore failed. Verify the backup and choose a new directory outside the snapshot.") from None
        raise ValueError("Backup failed. Check the existing database, destination space and any selected analysis files.") from None
    print(json.dumps(report, indent=2))


def serve(_conn, args):
    from ..api import serve as api_serve

    print(f"Starting Crumbs API at http://{args.host}:{args.port}/v1/ (Ctrl-C to stop)")
    api_serve(host=args.host, port=args.port)
    return 0


def label(_conn, args):
    from ..label_server import label_token, serve

    token = label_token(args.host)
    suffix = f"?token={token}" if token else ""
    print(f"labeler at http://{args.host}:{args.port}/{suffix} (Ctrl-C to stop)")
    if token:
        print("token required: open that exact URL once per device (it sets a cookie)")
    serve(host=args.host, port=args.port, token=token)
