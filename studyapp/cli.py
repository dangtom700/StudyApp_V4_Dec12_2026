"""`studyapp` console script.

    studyapp ingest articles   extract ../articles/*.pdf page by page
    studyapp ingest books      extract book PDFs (books/, then BOOK_ARCHIVE_DIR) page by page
    studyapp ingest fallback   import V2/V3 text for documents with no PDF text
    studyapp stats             corpus counts
"""
from __future__ import annotations

import argparse
import sys

from studyapp import db
from studyapp.config import load_paths
from studyapp.corpus.stats import corpus_counts
from studyapp.ingest.bootstrap import bootstrap
from studyapp.ingest.pdf import ingest_pdfs


def _print_counts(conn) -> None:
    for key, value in corpus_counts(conn).items():
        print(f"  {key:<18} {value:>10,}")


def _progress(done: int, total: int) -> None:
    print(f"\r  {done:,}/{total:,} documents", end="", flush=True)


def _ingest_pdfs(conn, paths, args, corpus: str, folders: list) -> None:
    print(f"extracting: {', '.join(str(f) for f in folders)}  (batch {args.batch}, jobs {args.jobs or 'auto'})")
    r = ingest_pdfs(conn, paths, folders, corpus, force=args.force, jobs=args.jobs,
                    batch=args.batch, limit=args.limit, progress=_progress)
    print(f"\n{r.seen:,} PDFs: extracted {r.extracted:,}, unchanged {r.unchanged:,}, "
          f"already extracted from the other library {r.in_other_corpus:,}, failed {len(r.failed):,}")
    for doc_id, error in r.failed[:20]:
        print(f"  failed  {doc_id}  {error}")
    if r.hash_mismatch:
        print(f"{len(r.hash_mismatch):,} file(s) whose bytes no longer hash to their name "
              f"(changed after renaming), e.g. {r.hash_mismatch[0]}")
    if r.not_hash_named:
        print(f"{len(r.not_hash_named):,} PDF(s) not named <sha256>.pdf were skipped, e.g. {r.not_hash_named[0]}")


def _ingest_articles(conn, paths, args) -> None:
    _ingest_pdfs(conn, paths, args, "articles", [paths.articles_dir])


def _ingest_books(conn, paths, args) -> None:
    archive = paths.book_archive_dir
    if archive is not None and not archive.is_dir():
        raise SystemExit(f"book archive {archive} not found -- is the external drive connected?")
    _ingest_pdfs(conn, paths, args, "books", [paths.books_dir, *([archive] if archive else [])])


def _ingest_fallback(conn, paths, args) -> None:
    r = bootstrap(conn, paths, force=args.force, progress=_progress)
    print()
    for w in r.warnings:
        print(f"warning: {w}", file=sys.stderr)
    if r.skipped_stage:
        print("inputs unchanged since the last run: nothing to do (--force to recheck)")
    else:
        print(f"inserted {r.inserted:,}, updated {r.updated:,}, re-chunked {r.rechunked:,}, "
              f"unchanged {r.unchanged:,}, left alone (have PDF text) {r.has_pdf_text:,}")


def cmd_ingest(args) -> int:
    paths = load_paths()
    print(f"root: {paths.root}\ndb:   {paths.db}")
    conn = db.connect(paths.db)
    try:
        {"articles": _ingest_articles, "books": _ingest_books, "fallback": _ingest_fallback}[args.source](conn, paths, args)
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

    p = sub.add_parser("ingest", help="extract text into the corpus")
    p.add_argument("source", choices=["articles", "books", "fallback"],
                   help="articles: PDFs in ARTICLES_DIR; books: PDFs in BOOKS_DIR and "
                        "BOOK_ARCHIVE_DIR (both page by page); fallback: V2/V3 text for "
                        "documents with no PDF text")
    p.add_argument("--force", action="store_true", help="redo every document, even if unchanged")
    p.add_argument("--jobs", type=int, default=0, help="extraction processes (default: CPUs - 1)")
    p.add_argument("--batch", type=int, default=100,
                   help="files in flight at once, committed together (default: 100)")
    p.add_argument("--limit", type=int, default=None, help="only the first N PDFs (for a trial run)")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("stats", help="print corpus counts")
    p.set_defaults(func=cmd_stats)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
