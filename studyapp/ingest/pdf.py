"""Extract PDFs page by page with PyMuPDF (ARCHITECTURE.md L1, "Pages kept").

V2 and V3 both lost page boundaries. Here every page is a `pages` row, the
document text is the pages joined by PAGE_SEP, and each chunk records the
pages it spans.

- doc_id is the file's stem (<sha256>.pdf), not a fresh hash of its bytes:
  a file compressed in place keeps its name and therefore its id. A stem that
  no longer matches the bytes is reported, never re-keyed.
- Incremental: a file whose size, mtime and extractor version match what was
  recorded is skipped without being opened. --force re-extracts everything.
- A PDF that fails to open is reported and left alone: if it had a row (e.g.
  bootstrap fallback text), that row stays.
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
from pathlib import Path
from typing import Iterable, Iterator

from studyapp.config import EMPTY_TEXT_MIN_WORDS, Paths
from studyapp.corpus.chunk import chunk_text, page_span, page_starts
from studyapp.ingest.identity import find_article_doi, is_sha256, provisional_kind
from studyapp.ingest.names import import_name_maps, titles
from studyapp.text import text_status

EXTRACT_VERSION = 1   # bump when extraction or cleaning changes: forces re-extraction
PAGE_SEP = "\f"       # form feed, the conventional page break; never occurs inside a page
COMMIT_EVERY = 100


@dataclass
class Extracted:
    doc_id: str
    path: Path
    size: int
    mtime_ns: int
    sha256: str
    pages: list[str] | None = None
    error: str | None = None


@dataclass
class IngestResult:
    seen: int = 0
    extracted: int = 0
    unchanged: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)      # (doc_id, error)
    hash_mismatch: list[str] = field(default_factory=list)          # stem != sha256(bytes)
    not_hash_named: list[str] = field(default_factory=list)


def _clean_page(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return text.replace("\x00", "").replace(PAGE_SEP, " ")


def extract_pdf(path: Path) -> Extracted:
    """Worker: read one PDF and return its page texts. Never raises."""
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)   # broken PDFs are reported, not printed

    st = path.stat()
    data = path.read_bytes()
    result = Extracted(path.stem.lower(), path, st.st_size, st.st_mtime_ns, hashlib.sha256(data).hexdigest())
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                result.error = "password protected"
            else:
                result.pages = [_clean_page(page.get_text()) for page in doc]
    except Exception as exc:  # noqa: BLE001 -- any MuPDF failure is a per-file result
        result.error = f"{type(exc).__name__}: {exc}"
    return result


def _extract_all(files: list[Path], jobs: int) -> Iterator[Extracted]:
    """Results in input order, with at most jobs*4 files in flight, so memory
    stays bounded however large the batch."""
    if jobs <= 1:
        yield from map(extract_pdf, files)
        return
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        it = iter(files)
        pending = deque(pool.submit(extract_pdf, f) for f in itertools.islice(it, jobs * 4))
        while pending:
            result = pending.popleft().result()
            nxt = next(it, None)
            if nxt is not None:
                pending.append(pool.submit(extract_pdf, nxt))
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


def ingest_pdfs(
    conn: sqlite3.Connection,
    paths: Paths,
    folder: Path,
    corpus: str,
    *,
    force: bool = False,
    jobs: int = 0,
    limit: int | None = None,
    progress=None,
) -> IngestResult:
    """Extract every <sha256>.pdf in `folder`. `corpus` is 'articles' or
    'books': it sets the provisional kind for files without a DOI and which
    name map supplies the title."""
    assert corpus in ("articles", "books")
    result = IngestResult()
    import_name_maps(conn, paths)
    title_of = titles(conn, prefer=corpus)

    files: list[Path] = []
    for f in sorted(folder.glob("*.pdf")):
        if is_sha256(f.stem.lower()):
            files.append(f)
        else:
            result.not_hash_named.append(f.name)   # not renamed yet: the hash stage's job
    if limit is not None:
        files = files[:limit]
    result.seen = len(files)

    stamps = {
        row[0]: row[1:]
        for row in conn.execute(
            "SELECT doc_id, file_size, file_mtime_ns, extract_version FROM documents WHERE text_source = 'pdf'"
        )
    }
    todo = []
    for f in files:
        st = f.stat()
        if not force and stamps.get(f.stem.lower()) == (st.st_size, st.st_mtime_ns, EXTRACT_VERSION):
            result.unchanged += 1
        else:
            todo.append(f)

    jobs = jobs or max(1, (os.cpu_count() or 2) - 1)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for i, ex in enumerate(_extract_all(todo, jobs), 1):
        if ex.error is not None:
            result.failed.append((ex.doc_id, ex.error))
        else:
            if ex.sha256 != ex.doc_id:
                result.hash_mismatch.append(ex.doc_id)
            doi = find_article_doi(ex.pages[0]) if ex.pages else None
            meta = {
                "kind": provisional_kind(doi, corpus == "books", len(ex.pages)),
                "title": title_of.get(ex.doc_id),
                "doi": doi,
                "source_path": paths.rel(ex.path),
            }
            _write(conn, ex, meta, now)
            result.extracted += 1
        if i % COMMIT_EVERY == 0:
            conn.commit()
            if progress:
                progress(i, len(todo))
    conn.commit()
    if progress:
        progress(len(todo), len(todo))
    return result
