"""Extract PDFs page by page with PyMuPDF (ARCHITECTURE.md L1, "Pages kept").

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
  bootstrap fallback text), that row stays.
- A document already extracted from the other corpus's folder (the same file
  in both libraries) is skipped, so each document is extracted once.
- Extraction runs in worker processes; only the main process writes SQLite.
"""
from __future__ import annotations

import hashlib
import itertools
import os
import sqlite3
import unicodedata
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Iterator

from studyapp.config import EMPTY_TEXT_MIN_WORDS, Paths
from studyapp.corpus.chunk import chunk_text, page_span, page_starts
from studyapp.ingest.identity import find_article_doi, is_sha256, provisional_kind
from studyapp.ingest.names import import_name_maps, refresh_titles, titles
from studyapp.text import text_status

EXTRACT_VERSION = 1   # bump when extraction or cleaning changes: forces re-extraction
PAGE_SEP = "\f"       # form feed, the conventional page break; never occurs inside a page
DEFAULT_BATCH = 100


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


def _extract_all(files: list[Path], jobs: int, window: int, verify_hash: bool) -> Iterator[Extracted]:
    """Results in input order, with at most `window` files in flight."""
    work = partial(extract_pdf, verify_hash=verify_hash)
    if jobs <= 1:
        yield from map(work, files)
        return
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        it = iter(files)
        pending = deque(pool.submit(work, f) for f in itertools.islice(it, max(window, jobs)))
        while pending:
            result = pending.popleft().result()
            nxt = next(it, None)
            if nxt is not None:
                pending.append(pool.submit(work, nxt))
            yield result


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
    corpus 'books':    kind 'book', no hashing; source_path is recorded as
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
    todo = []
    for f in files:
        row = existing.get(f.stem.lower())
        if row and not (row[0] or "").startswith(logical_prefix):
            result.in_other_corpus += 1
            continue
        st = f.stat()
        if not force and row and tuple(row[1:]) == (st.st_size, st.st_mtime_ns, EXTRACT_VERSION):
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
            doi = find_article_doi(ex.pages[0]) if ex.pages else None
            meta = {
                "kind": "book" if corpus == "books" else provisional_kind(doi, False, len(ex.pages)),
                "title": title_of.get(ex.doc_id),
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
    conn.commit()
    if progress:
        progress(len(todo), len(todo))
    return result
