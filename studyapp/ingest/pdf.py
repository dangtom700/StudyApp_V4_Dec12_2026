"""Extract PDFs page by page with PyMuPDF (docs/architecture.md L1, "Pages kept").

V2 and V3 both lost page boundaries. Here every page is a `pages` row, the
document text is the pages joined by PAGE_SEP, and each chunk records the
pages it spans.

- doc_id is the file's stem (<sha256>.pdf), not a fresh hash of its bytes:
  a file compressed in place keeps its name and therefore its id. For
  articles a stem that no longer matches the bytes is reported; books are not
  hashed (V2 compressed them in place, so a mismatch is expected, and reading
  a several-hundred-MB book into memory just to hash it isn't worth it).
- Incremental: a file whose size, mtime and extractor version match what was
  recorded is skipped without being opened. --force re-extracts everything.
- Batched: at most `batch` files are in flight; each document is committed
  as soon as it is written, so an interruption loses nothing finished and the
  write lock is never held while PDFs are being read.
- A PDF that fails to open is reported and left alone: if it had a row (e.g.
  V2 fallback text), that row stays.
- A document already extracted from the other corpus's folder (the same file
  in both libraries) is skipped, so each document is extracted once.
- Extraction runs in worker processes; only the main process writes SQLite.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import unicodedata
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Iterator

from studyapp.config import BOOK_MIN_PAGES, EMPTY_TEXT_MIN_WORDS, Paths
from studyapp.corpus.chunk import chunk_text, page_span, page_starts
from studyapp.corpus.doi_match import effective_doi
from studyapp.ingest.identity import is_sha256, page1_doi, provisional_kind
from studyapp.ingest.names import import_name_maps, refresh_titles, titles
from studyapp.text import text_status

EXTRACT_VERSION = 1   # bump when extraction or cleaning changes: forces re-extraction
PAGE_SEP = "\f"       # form feed, the conventional page break; never occurs inside a page
# exFAT and FAT (the book archive) keep modification times in 2-second steps, so moving a file there changes its mtime.
MTIME_SLACK_NS = 2 * 10**9
DEFAULT_BATCH = 100
PDF_TIMEOUT = 600.0         # s per file; books average ~1 s. A file past this is reported failed, not waited on


@dataclass
class Extracted:
    doc_id: str
    path: Path
    size: int
    mtime_ns: int
    sha256: str | None
    pages: list[str] | None = None
    error: str | None = None


@dataclass
class IngestResult:
    seen: int = 0
    extracted: int = 0
    unchanged: int = 0
    in_other_corpus: int = 0                                        # extracted from the other folder
    failed: list[tuple[str, str]] = field(default_factory=list)      # (doc_id, error)
    hash_mismatch: list[str] = field(default_factory=list)          # stem != sha256(bytes)
    not_hash_named: list[str] = field(default_factory=list)
    papers_in_books: int = 0                                        # short, with a DOI: now articles
    refused_retracted: int = 0                                      # in `retractions`: never ingested


def clean_page(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return text.replace("\x00", "").replace(PAGE_SEP, " ")


def _sha256_file(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def extract_pdf(path: Path, verify_hash: bool = True) -> Extracted:
    """Worker: return one PDF's page texts. Never raises. Opens the file by
    path, so MuPDF reads it as needed instead of holding all of it in memory."""
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)   # broken PDFs are reported, not printed

    st = path.stat()
    result = Extracted(path.stem.lower(), path, st.st_size, st.st_mtime_ns, None)
    try:
        if verify_hash:
            result.sha256 = _sha256_file(path)
        with pymupdf.open(path) as doc:
            if doc.needs_pass:
                result.error = "password protected"
            else:
                result.pages = [clean_page(page.get_text()) for page in doc]
    except Exception as exc:  # noqa: BLE001 -- any MuPDF/IO failure is a per-file result
        result.error = f"{type(exc).__name__}: {exc}"
    return result


def _failed(path: Path, error: str) -> Extracted:
    try:
        st = path.stat()
        size, mtime = st.st_size, st.st_mtime_ns
    except OSError:
        size, mtime = 0, 0
    return Extracted(path.stem.lower(), path, size, mtime, None, error=error)


def _kill(pool: ProcessPoolExecutor) -> None:
    """Stop a pool whose worker hangs or died: shutdown() alone would wait for
    a hung worker forever (Python 3.14 has kill_workers(); 3.12 does not)."""
    for proc in list((getattr(pool, "_processes", None) or {}).values()):
        try:
            proc.kill()
        except OSError:
            pass
    pool.shutdown(wait=True, cancel_futures=True)


def _extract_all(files: list[Path], jobs: int, window: int, verify_hash: bool, *,
                 work=None, timeout: float | None = None) -> Iterator[Extracted]:
    """Results in input order, with at most `window` files in flight.

    A file that kills its worker (a MuPDF crash, out of memory) or runs past
    `timeout` comes back as a failed Extracted, and the run goes on: before,
    the crash stopped the stage and a hang stalled it for good, and since
    failures aren't stored, every rerun hit the same file again. After a
    break, the files that were in flight are redone one at a time in a
    single worker, which tells exactly which one is at fault; then a fresh
    pool takes the rest. `work`: the per-file function (tests)."""
    work = work or partial(extract_pdf, verify_hash=verify_hash)
    timeout = timeout or PDF_TIMEOUT
    if jobs <= 1:
        yield from map(work, files)
        return
    todo = deque(files)
    while todo:
        pool = _started(jobs, work)
        pending: deque = deque()            # (path, future), in input order
        hung = None                         # the file that ran past the timeout
        try:
            while todo and len(pending) < max(window, jobs):
                f = todo.popleft()
                pending.append((f, pool.submit(work, f)))
            while pending:
                # The head was submitted first, so it has had a worker at
                # least this long: the wait never exceeds its running time.
                try:
                    result = pending[0][1].result(timeout=timeout)
                except BrokenProcessPool:
                    break
                except FutureTimeout:
                    hung = pending[0][0]
                    break
                pending.popleft()
                if todo:
                    f = todo.popleft()
                    pending.append((f, pool.submit(work, f)))
                yield result
        finally:
            if pending:
                _kill(pool)
            else:
                pool.shutdown(wait=True, cancel_futures=True)
        yield from _isolate(pending, work, timeout, hung)


def _ready(_work) -> None:
    """A no-op task. Its argument is the per-file function, so unpickling it
    imports that function's module in the worker."""


START_TIMEOUT = 120.0       # s for a new pool's workers to start; past it, the start-up hangs


def _started(jobs: int, work) -> ProcessPoolExecutor:
    """A pool whose workers are up and have imported `work`'s module, so a
    timeout measures extraction, not process start-up. On Windows a worker is
    a fresh Python: under load, starting one took longer than the tests' 4 s
    timeout, and a healthy file or a crash was reported as timed out.
    Best effort: a worker that dies or hangs while starting must not stop the
    stage (review, 2026-12-13), so the pool is then replaced by a fresh one,
    not warmed, and each file meets the failure as before."""
    pool = ProcessPoolExecutor(max_workers=jobs)
    try:
        for fut in [pool.submit(_ready, work) for _ in range(jobs)]:
            fut.result(timeout=START_TIMEOUT)
        return pool
    except (BrokenProcessPool, FutureTimeout):
        _kill(pool)
        return ProcessPoolExecutor(max_workers=jobs)


def _isolate(pending, work, timeout: float, hung: Path | None) -> Iterator[Extracted]:
    """The files in flight when a pool broke, in order: results that were
    already back are kept; the rest are run one at a time."""
    single = None
    try:
        for f, fut in pending:
            if fut.done() and not fut.cancelled() and fut.exception() is None:
                yield fut.result()
                continue
            if f == hung:                   # already waited for once: not again
                yield _failed(f, f"extraction timed out after {timeout:.0f} s")
                continue
            single = single or _started(1, work)
            try:
                yield single.submit(work, f).result(timeout=timeout)
            except BrokenProcessPool:
                yield _failed(f, "the extractor crashed on this file (its worker process died)")
                _kill(single)
                single = None
            except FutureTimeout:
                yield _failed(f, f"extraction timed out after {timeout:.0f} s")
                _kill(single)
                single = None
    finally:
        if single is not None:
            single.shutdown(wait=True, cancel_futures=True)


def _write(conn: sqlite3.Connection, ex: Extracted, meta: dict, now: str) -> None:
    pages = ex.pages or []
    text = PAGE_SEP.join(pages)
    status = text_status(text, EMPTY_TEXT_MIN_WORDS)
    cols = {
        **meta,
        "page_count": len(pages),
        "text_status": status,
        "text_source": "pdf",
        "file_size": ex.size,
        "file_mtime_ns": ex.mtime_ns,
        "extract_version": EXTRACT_VERSION,
        "ingested_at": now,
    }
    names = ", ".join(cols)
    conn.execute(
        f"INSERT INTO documents(doc_id, {names}) VALUES (?{',?' * len(cols)}) "
        f"ON CONFLICT(doc_id) DO UPDATE SET {', '.join(f'{c} = excluded.{c}' for c in cols)}",
        (ex.doc_id, *cols.values()),
    )
    conn.execute(
        "INSERT INTO doc_text(doc_id, text_sha256, text) VALUES (?,?,?) "
        "ON CONFLICT(doc_id) DO UPDATE SET text_sha256 = excluded.text_sha256, text = excluded.text",
        (ex.doc_id, hashlib.sha256(text.encode("utf-8")).hexdigest(), text),
    )
    conn.execute("DELETE FROM pages WHERE doc_id = ?", (ex.doc_id,))
    conn.executemany(
        "INSERT INTO pages(doc_id, page_no, text) VALUES (?,?,?)",
        [(ex.doc_id, n, t) for n, t in enumerate(pages, 1)],
    )
    conn.execute("DELETE FROM chunks WHERE doc_id = ?", (ex.doc_id,))
    if status == "ok":
        starts = page_starts(pages, len(PAGE_SEP))
        conn.executemany(
            "INSERT INTO chunks(doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
            "VALUES (?,?,?,?,?,?,?)",
            [(ex.doc_id, c.seq, c.char_start, c.char_end, *page_span(c, starts), c.n_tokens)
             for c in chunk_text(text)],
        )


def _list_pdfs(folders: list[Path], result: IngestResult) -> list[Path]:
    """<sha256>.pdf files across `folders`; a stem in several folders is taken
    from the first one."""
    found: dict[str, Path] = {}
    for folder in folders:
        if not folder.is_dir():
            continue
        for f in sorted(folder.glob("*.pdf")):
            stem = f.stem.lower()
            if not is_sha256(stem):
                result.not_hash_named.append(f.name)   # not renamed yet: the hash stage's job
            else:
                found.setdefault(stem, f)
    return [found[s] for s in sorted(found)]


def _same_stamp(stored: tuple, st: os.stat_result) -> bool:
    """Is the file as it was at extraction (size, mtime, version of the extractor)?"""
    size, mtime_ns, version = stored
    return (version == EXTRACT_VERSION and size == st.st_size and mtime_ns is not None
            and abs(st.st_mtime_ns - mtime_ns) <= MTIME_SLACK_NS)


def _file_papers(conn: sqlite3.Connection) -> int:
    """Papers dropped into the books folder become articles: under BOOK_MIN_PAGES and
    with a DOI that isn't a book's (10.1007/978-...). Length alone won't do: real
    books run from 50 pages. Run over the whole library, so files ingested before
    this rule (2026-12-24) are fixed without being read again."""
    return conn.execute(
        "UPDATE documents SET kind = 'article' WHERE kind = 'book' AND source_path LIKE 'books/%' "
        "AND text_source = 'pdf' AND page_count < ? AND doi IS NOT NULL AND doi NOT LIKE '%/978%'",
        (BOOK_MIN_PAGES,)).rowcount


def ingest_pdfs(
    conn: sqlite3.Connection,
    paths: Paths,
    folders: list[Path],
    corpus: str,
    *,
    force: bool = False,
    jobs: int = 0,
    batch: int = DEFAULT_BATCH,
    limit: int | None = None,
    progress=None,
) -> IngestResult:
    """Extract every <sha256>.pdf in `folders`.

    corpus 'articles': kind from DOI/page count, stems verified against bytes.
    corpus 'books':    kind 'book' (a short paper: see _file_papers), no hashing; source_path is recorded as
                       books/<name> wherever the file sits (books/ or the
                       external archive), since Move-Pdf.ps1 moves it between them.
    """
    assert corpus in ("articles", "books")
    logical_dir = paths.articles_dir if corpus == "articles" else paths.books_dir
    logical_prefix = paths.rel(logical_dir) + "/"
    result = IngestResult()
    import_name_maps(conn, paths)
    conn.commit()
    refresh_titles(conn)
    title_of = titles(conn, prefer=corpus)

    files = _list_pdfs(folders, result)
    if limit is not None:
        files = files[:limit]
    result.seen = len(files)

    existing = {
        row[0]: row[1:]
        for row in conn.execute(
            "SELECT doc_id, source_path, file_size, file_mtime_ns, extract_version "
            "FROM documents WHERE text_source = 'pdf'"
        )
    }
    # A file kept out as retracted (prep/retraction.py) whose PDF is still here, e.g.
    # a book on a drive that was out when it was removed: never ingested again.
    refused = ({d for (d,) in conn.execute("SELECT doc_id FROM retractions WHERE doc_id IS NOT NULL")}
               if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'retractions'").fetchone() else set())
    todo = []
    for f in files:
        if f.stem.lower() in refused:
            result.refused_retracted += 1
            continue
        row = existing.get(f.stem.lower())
        if row and not (row[0] or "").startswith(logical_prefix):
            result.in_other_corpus += 1
            continue
        st = f.stat()
        if not force and row and _same_stamp(row[1:], st):
            result.unchanged += 1
        else:
            todo.append(f)

    jobs = jobs or max(1, (os.cpu_count() or 2) - 1)
    batch = max(1, batch)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results = _extract_all(todo, jobs, window=batch, verify_hash=corpus == "articles")
    for i, ex in enumerate(results, 1):
        if ex.error is not None:
            result.failed.append((ex.doc_id, ex.error))
        else:
            if ex.sha256 is not None and ex.sha256 != ex.doc_id:
                result.hash_mismatch.append(ex.doc_id)
            page1 = page1_doi(ex.pages[0]) if ex.pages else None
            # Read per document, not once per run: `meta --doi` takes no run lock, and an
            # owner DOI set while a long run extracts must not be overwritten from a snapshot.
            row = conn.execute("SELECT doi, source FROM doc_doi WHERE doc_id = ?", (ex.doc_id,)).fetchone()
            doi = effective_doi(page1, row)
            # Any DOI makes it an article; after the owner's "none" it keeps the kind it
            # has: kind must not flip because of `meta --doi` (it moves the vault note).
            kept = (conn.execute("SELECT kind FROM documents WHERE doc_id = ?", (ex.doc_id,)).fetchone()
                    if row == (None, "owner") else None)
            meta = {
                "kind": kept[0] if kept else "book" if corpus == "books" else provisional_kind(page1 or doi, len(ex.pages)),
                # the owner's title read now too: `meta --title` may have set it during the run
                "title": (conn.execute("SELECT title FROM doc_title WHERE doc_id = ?", (ex.doc_id,)).fetchone()
                          or (title_of.get(ex.doc_id),))[0],
                "doi": doi,
                "source_path": logical_prefix + ex.path.name,
            }
            _write(conn, ex, meta, now)
            # Commit each document as soon as it is written: the write lock is
            # held for the inserts only, never while the next PDFs are being
            # extracted, so another stage can share the database meanwhile.
            conn.commit()
            result.extracted += 1
        if progress and i % batch == 0:
            progress(i, len(todo))
    if corpus == "books":
        result.papers_in_books = _file_papers(conn)
    conn.commit()
    if progress:
        progress(len(todo), len(todo))
    return result
