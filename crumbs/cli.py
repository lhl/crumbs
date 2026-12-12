"""Crumbs builds a private, searchable travel and food history."""

import argparse
from contextlib import closing
import sqlite3

from . import config, db
from .commands import archive, imports, models, queries, stages


def parser():
    ap = argparse.ArgumentParser(prog="crumbs", description=__doc__,
                                 epilog="Use crumbs COMMAND --help for options.")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def add(name, handler, help, *, store=True):
        command = sub.add_parser(name, help=help, description=help)
        command.set_defaults(handler=handler, needs_store=store, error=command.error)
        return command

    for group in (archive, imports, stages, models, queries):
        group.register(add)
    return ap


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if not args.needs_store:
            return args.handler(None, args) or 0
        with closing(db.connect(config.DB_PATH)) as conn:
            db.init_schema(conn)
            return args.handler(conn, args) or 0
    except (OSError, UnicodeError, sqlite3.Error, RecursionError, OverflowError):
        # A system error can contain an input path or the contents of a record.
        args.error(f"{args.cmd} failed. Check the input, store permissions and required tools.")
    except ValueError as exc:
        args.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
