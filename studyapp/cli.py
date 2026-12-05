"""`studyapp` console script.

    studyapp add articles|books        new downloads end to end:
        dedupe -> compress -> hash -> ingest -> vectors   (each also runs alone)
    studyapp ingest articles   extract ../articles/*.pdf page by page
    studyapp ingest books      extract book PDFs (books/, then BOOK_ARCHIVE_DIR) page by page
    studyapp ingest fallback   import V2/V3 text for documents with no PDF text
    studyapp vectors           tokenize new/changed documents, rebuild the TF-IDF index
    studyapp query [FILE]      rank books and articles against a prompt (default: PROMPT.txt)
    studyapp stats             corpus counts
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from studyapp import db
from studyapp.config import REPO_DIR, load_paths
from studyapp.corpus.stats import corpus_counts
from studyapp.ingest.bootstrap import bootstrap
from studyapp.corpus.vectors import build_index, index_dir, update_terms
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


def cmd_vectors(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        print("tokenizing documents whose text changed...")
        updated, unchanged = update_terms(conn, jobs=args.jobs, progress=_progress)
        print(f"\n  tokenized {updated:,}, unchanged {unchanged:,}")
        info = build_index(conn, index_dir(paths.db), force=args.force)
        if info.skipped:
            print("index is current: nothing to rebuild")
        else:
            print(f"index: {info.n_docs:,} documents x {info.n_stems:,} stems, "
                  f"{info.nnz:,} nonzeros -> {index_dir(paths.db)}")
    finally:
        conn.close()
    return 0


KIND_TAG = {"book": "Book", "article": "Article"}


def cmd_query(args) -> int:
    from studyapp.use.query import load_index, rank, read_prompt, unindexed_count

    paths = load_paths()
    prompt_path = args.prompt_file
    if not prompt_path.is_file():
        raise SystemExit(f"prompt file not found: {prompt_path}")
    text = read_prompt(prompt_path)
    if not text:
        raise SystemExit(f"prompt is empty -- write your query in {prompt_path}")
    directory = index_dir(paths.db)
    if not (directory / "doc_tfidf.npz").is_file():
        raise SystemExit("no index yet -- run `studyapp vectors` first")

    index = load_index(directory)
    conn = db.connect(paths.db)
    try:
        result = rank(index, conn, text, top=None if args.all else args.top, kind=args.kind)
        missing = unindexed_count(conn, index)
    finally:
        conn.close()

    print(f"Prompt: {prompt_path.name} ({len(text.split()):,} words, {result.n_terms} terms"
          + (f"; not in the index: {', '.join(result.ignored[:8])}{' ...' if len(result.ignored) > 8 else ''}"
             if result.ignored else "") + ")")
    if missing:
        print(f"note: {missing:,} document(s) ingested since the last `studyapp vectors` are not searched")
    if not result.hits:
        print("No matching documents.")
        return 0
    print(f"{result.n_matching:,} matching documents, showing {len(result.hits):,}\n")
    indent = " " * 23
    print(f"{'Rank':>4}  {'Score':>6}  {'Kind':<7}  File hash / Name")
    print(f"{'-' * 4}  {'-' * 6}  {'-' * 7}  {'-' * 68}")
    for h in result.hits:
        print(f"{h.rank:>4}  {h.score:>6.4f}  {KIND_TAG.get(h.kind, h.kind):<7}  {h.doc_id}")
        print(f"{indent}{h.title or '(no recorded name)'}")
        if args.explain:
            print(f"{indent}matched on: {', '.join(h.terms)}")
    return 0


def _incoming_folder(paths, corpus: str):
    """Where new downloads are dropped: articles/ or books/ (never the archive)."""
    return paths.articles_dir if corpus == "articles" else paths.books_dir


def _human(n: int) -> str:
    for unit, scale in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if n >= scale:
            return f"{n / scale:.1f} {unit}"
    return f"{n} B"


def _run_dedupe(conn, paths, args) -> None:
    from studyapp.prep.dedupe import dedupe

    folder = _incoming_folder(paths, args.corpus)
    r = dedupe(conn, folder, args.corpus, dry_run=args.dry_run, delete=getattr(args, "delete", False),
               threshold=getattr(args, "threshold", 0.95))
    print(f"dedupe {folder}: {len(r.unique):,} new, {len(r.duplicates):,} duplicate(s)")
    for d in r.duplicates:
        print(f"  [{d.tier:<13}] {d.name[:60]:<60} = {d.keeper[:16]}...  {d.action}")
    if r.unscreened:
        print(f"  {len(r.unscreened):,} file(s) have no text layer and matched nothing exactly "
              f"(scans): could not be screened by content")


def _run_compress(conn, paths, args) -> None:
    from studyapp.prep.compress import compress

    folders = [_incoming_folder(paths, args.corpus)]
    if getattr(args, "library", False) and args.corpus == "books" and paths.book_archive_dir:
        folders.append(paths.book_archive_dir)

    def progress(i, total, row):
        print(f"  [{i:>4}/{total}] {row['status']:<16} {_human(row['in_bytes']):>9} -> "
              f"{_human(row['out_bytes']):>9}  {row['file'][:60]}")

    r = compress(conn, paths, folders, preset=args.preset, jobs=args.jobs, library=getattr(args, "library", False),
                 limit=getattr(args, "limit", None), dry_run=args.dry_run, force=getattr(args, "force", False),
                 progress=progress)
    print(f"compress: {len(r.todo):,} to process, {r.skipped:,} already compressed (skipped)")
    if args.dry_run:
        for f in r.todo[:20]:
            print(f"  [would] {_human(f.stat().st_size):>9}  {f.name}")
    elif r.rows:
        print(f"  {_human(r.bytes_in)} -> {_human(r.bytes_out)}")


def _run_hash(conn, paths, args) -> None:
    from studyapp.prep.hashing import hash_incoming

    r = hash_incoming(conn, paths, _incoming_folder(paths, args.corpus), args.corpus, dry_run=args.dry_run)
    verb = "would rename" if args.dry_run else "renamed"
    print(f"hash: {verb} {len(r.renamed):,}, byte-identical duplicates {len(r.duplicates):,}, skipped {len(r.skipped):,}")
    for name, reason in r.skipped:
        print(f"  [skipped] {name}: {reason}")


def cmd_dedupe(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        _run_dedupe(conn, paths, args)
    finally:
        conn.close()
    return 0


def cmd_sweep(args) -> int:
    from studyapp.prep.dedupe import sweep

    conn = db.connect(load_paths().db)
    try:
        groups = sweep(conn)
        meta = {d: (k, t) for d, k, t in conn.execute("SELECT doc_id, kind, title FROM documents")}
    finally:
        conn.close()
    extra = sum(len(g.others) for g in groups)
    print(f"{len(groups):,} item(s) held more than once in the library ({extra:,} extra copies). Report only.")
    for g in groups[: args.show]:
        kind, title = meta.get(g.keeper, ("?", None))
        print(f"\n  [{g.tier}] {KIND_TAG.get(kind, kind)}: {title or '(no name)'}")
        print(f"    keep  {g.keeper}")
        for other in g.others:
            print(f"    extra {other}  {meta.get(other, ('', ''))[1] or ''}")
    return 0


def cmd_compress(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        _run_compress(conn, paths, args)
    finally:
        conn.close()
    return 0


def cmd_hash(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        _run_hash(conn, paths, args)
    finally:
        conn.close()
    return 0


def cmd_add(args) -> int:
    """New downloads, end to end: dedupe -> compress -> hash -> ingest -> vectors."""
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        print("[1/5] dedupe");   _run_dedupe(conn, paths, args)
        print("[2/5] compress"); _run_compress(conn, paths, args)
        print("[3/5] hash");     _run_hash(conn, paths, args)
        if args.dry_run:
            print("--dry-run: stopping before ingest; nothing was changed")
            return 0
        print("[4/5] ingest")
        args.force, args.limit, args.batch = False, None, 8
        (_ingest_articles if args.corpus == "articles" else _ingest_books)(conn, paths, args)
    finally:
        conn.close()
    print("[5/5] vectors")
    return cmd_vectors(argparse.Namespace(jobs=args.jobs, force=False))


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
                   help="files in flight at once (default: 100); each file is committed when done")
    p.add_argument("--limit", type=int, default=None, help="only the first N PDFs (for a trial run)")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("vectors", help="tokenize new/changed documents and rebuild the TF-IDF index")
    p.add_argument("--jobs", type=int, default=0, help="tokenizer processes (default: CPUs - 1)")
    p.add_argument("--force", action="store_true", help="rebuild the index even if it looks current")
    p.set_defaults(func=cmd_vectors)

    p = sub.add_parser("query", help="rank books and articles against a free-text prompt")
    p.add_argument("prompt_file", nargs="?", type=Path, default=REPO_DIR / "PROMPT.txt",
                   help="file holding the prompt; # lines are ignored (default: PROMPT.txt)")
    p.add_argument("--top", type=int, default=20, help="show the top N results (default: 20)")
    p.add_argument("--all", action="store_true", help="show every matching document")
    p.add_argument("--kind", choices=["book", "article"], help="only books or only articles")
    p.add_argument("--explain", action="store_true", help="show the stems each result matched on")
    p.set_defaults(func=cmd_query)

    corpus_help = "which library's new downloads: articles/ or books/"

    p = sub.add_parser("dedupe", help="move incoming PDFs that are already in the library to _duplicates/")
    p.add_argument("corpus", choices=["articles", "books"], help=corpus_help)
    p.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    p.add_argument("--delete", action="store_true", help="delete duplicates instead of moving them")
    p.add_argument("--threshold", type=float, default=0.95, help="Jaccard threshold for the fuzzy tier")
    p.set_defaults(func=cmd_dedupe)

    p = sub.add_parser("sweep", help="report items held more than once in the library (same text or DOI)")
    p.add_argument("--show", type=int, default=30, help="how many groups to list (default: 30)")
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("compress", help="compress PDFs in place with Ghostscript (verified, never twice)")
    p.add_argument("corpus", choices=["articles", "books"], help=corpus_help)
    p.add_argument("--preset", default="ebook", choices=["screen", "ebook", "printer", "prepress"])
    p.add_argument("--jobs", type=int, default=0, help="parallel Ghostscript processes (default: CPUs - 2)")
    p.add_argument("--library", action="store_true",
                   help="also compress hash-named library files never compressed before (books: incl. the archive)")
    p.add_argument("--limit", type=int, default=None, help="at most N files (largest first)")
    p.add_argument("--force", action="store_true", help="ignore the log (lossy: images degrade each pass)")
    p.add_argument("--dry-run", action="store_true", help="list what would be compressed")
    p.set_defaults(func=cmd_compress)

    p = sub.add_parser("hash", help="rename incoming PDFs to <sha256>.pdf, recording their names")
    p.add_argument("corpus", choices=["articles", "books"], help=corpus_help)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_hash)

    p = sub.add_parser("add", help="new downloads end to end: dedupe, compress, hash, ingest, vectors")
    p.add_argument("corpus", choices=["articles", "books"], help=corpus_help)
    p.add_argument("--preset", default="ebook", choices=["screen", "ebook", "printer", "prepress"])
    p.add_argument("--jobs", type=int, default=0, help="worker processes")
    p.add_argument("--dry-run", action="store_true", help="screen, list compression and renames; change nothing")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("stats", help="print corpus counts")
    p.set_defaults(func=cmd_stats)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
