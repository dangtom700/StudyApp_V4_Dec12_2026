"""`studyapp` console script. M0: ingest (bootstrap import) and stats."""
from __future__ import annotations

import argparse
import sys

from studyapp import db
from studyapp.config import load_paths
from studyapp.ingest.bootstrap import bootstrap, corpus_counts


def _print_counts(conn) -> None:
    for key, value in corpus_counts(conn).items():
        print(f"  {key:<16} {value:>9,}")


def cmd_ingest(args) -> int:
    paths = load_paths()
    print(f"root: {paths.root}\ndb:   {paths.db}")
    conn = db.connect(paths.db)
    try:
        progress = lambda done, total: print(f"\r  {done:,}/{total:,} documents", end="", flush=True)  # noqa: E731
        result = bootstrap(conn, paths, force=args.force, progress=progress)
        print()
        for w in result.warnings:
            print(f"warning: {w}", file=sys.stderr)
        if result.skipped_stage:
            print("inputs unchanged since the last run: nothing to do (use --force to recheck every document)")
        else:
            print(f"inserted {result.inserted:,}, updated {result.updated:,}, "
                  f"re-chunked {result.rechunked:,}, unchanged {result.unchanged:,}")
        _print_counts(conn)
    finally:
        conn.close()
    return 0


def cmd_stats(args) -> int:
    conn = db.connect(load_paths().db)
    try:
        _print_counts(conn)
    finally:
        conn.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="studyapp")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ingest", help="import V2 raw_text and V3 article_text (bootstrap)")
    p.add_argument("--force", action="store_true", help="recheck every document even if inputs look unchanged")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("stats", help="print corpus counts")
    p.set_defaults(func=cmd_stats)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
