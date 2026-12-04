"""Import the text V2 and V3 already extracted, without re-reading any PDF.

- V2 data/raw_text/<sha256>.txt   -> kind 'book' (provisional)
- V3 article_text.full_text       -> kind from DOI and page count (provisional)

Documents with the same SHA-256 collapse into one row; doc_sources keeps both
provenances. pages stay empty (both sources lost page breaks); chunks carry
character offsets only.

Idempotent: a document whose metadata and text hash are unchanged is skipped,
so a second run writes nothing. A build_state fingerprint over the inputs lets
an unchanged run skip reading the text altogether.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from studyapp import db
from studyapp.config import EMPTY_TEXT_MIN_WORDS, Paths
from studyapp.corpus.chunk import chunk_text
from studyapp.ingest.identity import (
    clean_title,
    doi_from_v3_file_id,
    is_sha256,
    provisional_kind,
)

STAGE = "bootstrap"
COMMIT_EVERY = 200
_ALPHA_WORD_RE = re.compile(r"[^\W\d_]{2,}")


@dataclass
class _Source:
    """Everything known about one SHA-256 before its text is read."""
    doc_id: str
    v2_path: Path | None = None
    v3_file_id: str | None = None
    v3_page_count: int | None = None


@dataclass
class BootstrapResult:
    inserted: int = 0
    updated: int = 0
    rechunked: int = 0
    unchanged: int = 0
    skipped_stage: bool = False
    warnings: list[str] = field(default_factory=list)


# --- Reading the sources (read-only) ----------------------------------------

def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _book_titles(paths: Paths) -> dict[str, str]:
    """{sha: title}. A hash may map to several names: take the first."""
    return {sha: clean_title(names[0]) for sha, names in _load_json(paths.book_names).items() if names}


def _article_titles(paths: Paths) -> dict[str, str]:
    return {sha: clean_title(name) for sha, name in _load_json(paths.article_names).items()}


def _collect_sources(paths: Paths, v3: sqlite3.Connection | None, result: BootstrapResult) -> dict[str, _Source]:
    sources: dict[str, _Source] = {}
    if paths.v2_raw_text.is_dir():
        for txt in paths.v2_raw_text.glob("*.txt"):
            sha = txt.stem.lower()
            if not is_sha256(sha):
                result.warnings.append(f"V2 file not named by SHA-256, skipped: {txt.name}")
                continue
            sources[sha] = _Source(sha, v2_path=txt)
    else:
        result.warnings.append(f"V2 raw_text not found: {paths.v2_raw_text}")

    if v3 is not None:
        for file_id, sha, page_count in v3.execute(
            "SELECT file_id, content_sha256, page_count FROM file_info"
        ):
            src = sources.setdefault(sha.lower(), _Source(sha.lower()))
            src.v3_file_id, src.v3_page_count = file_id, page_count
    else:
        result.warnings.append(f"V3 database not found: {paths.v3_db}")
    return sources


def _read_text(src: _Source, v3: sqlite3.Connection | None) -> str:
    """V3's text when it has any (same extractor, already NFKC), else V2's."""
    text = ""
    if src.v3_file_id is not None and v3 is not None:
        row = v3.execute("SELECT full_text FROM article_text WHERE file_id = ?", (src.v3_file_id,)).fetchone()
        text = row[0] if row and row[0] else ""
    if not text.strip() and src.v2_path is not None:
        text = src.v2_path.read_text(encoding="utf-8", errors="replace")
    return unicodedata.normalize("NFKC", text)


def _fingerprint(paths: Paths, v3: sqlite3.Connection | None) -> str:
    """Changes whenever any input could have: V2 file list/sizes/mtimes,
    V3 row count and latest ingest, both name maps."""
    h = hashlib.sha256()
    if paths.v2_raw_text.is_dir():
        for txt in sorted(paths.v2_raw_text.glob("*.txt")):
            st = txt.stat()
            h.update(f"{txt.name}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    if v3 is not None:
        h.update(repr(v3.execute("SELECT count(*), max(ingested_at) FROM file_info").fetchone()).encode())
    for p in (paths.book_names, paths.article_names):
        if p.is_file():
            st = p.stat()
            h.update(f"{p.name}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


# --- Writing V4 ---------------------------------------------------------------

def _text_status(text: str) -> str:
    n = sum(1 for _ in itertools.islice(_ALPHA_WORD_RE.finditer(text), EMPTY_TEXT_MIN_WORDS))
    return "ok" if n >= EMPTY_TEXT_MIN_WORDS else "empty"


def _write_chunks(conn: sqlite3.Connection, doc_id: str, text: str, status: str) -> None:
    conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
    if status != "ok":
        return
    conn.executemany(
        "INSERT INTO chunks(doc_id, seq, char_start, char_end, n_tokens) VALUES (?,?,?,?,?)",
        [(doc_id, c.seq, c.char_start, c.char_end, c.n_tokens) for c in chunk_text(text)],
    )


def _upsert(conn: sqlite3.Connection, meta: dict, text: str, now: str, result: BootstrapResult) -> None:
    doc_id = meta["doc_id"]
    text_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    cols = ("kind", "title", "doi", "page_count", "source_path", "text_status")

    old = conn.execute(
        f"SELECT {', '.join(cols)} FROM documents WHERE doc_id = ?", (doc_id,)
    ).fetchone()
    old_sha = conn.execute("SELECT text_sha256 FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()
    text_changed = old_sha is None or old_sha[0] != text_sha
    new_values = tuple(meta[c] for c in cols)

    if old is None:
        conn.execute(
            f"INSERT INTO documents(doc_id, {', '.join(cols)}, ingested_at) VALUES (?{',?' * len(cols)}, ?)",
            (doc_id, *new_values, now),
        )
        result.inserted += 1
    elif tuple(old) != new_values or text_changed:
        conn.execute(
            f"UPDATE documents SET {', '.join(f'{c} = ?' for c in cols)}"
            f"{', ingested_at = ?' if text_changed else ''} WHERE doc_id = ?",
            (*new_values, *((now,) if text_changed else ()), doc_id),
        )
        result.updated += 1
    else:
        result.unchanged += 1

    if text_changed:
        conn.execute(
            "INSERT INTO doc_text(doc_id, text_sha256, text) VALUES (?,?,?) "
            "ON CONFLICT(doc_id) DO UPDATE SET text_sha256 = excluded.text_sha256, text = excluded.text",
            (doc_id, text_sha, text),
        )
        _write_chunks(conn, doc_id, text, meta["text_status"])
        result.rechunked += 1

    for corpus, ref in meta["sources"]:
        conn.execute(
            "INSERT INTO doc_sources(doc_id, corpus, ref) VALUES (?,?,?) "
            "ON CONFLICT(doc_id, corpus) DO UPDATE SET ref = excluded.ref WHERE ref != excluded.ref",
            (doc_id, corpus, ref),
        )


def bootstrap(conn: sqlite3.Connection, paths: Paths, force: bool = False, progress=None) -> BootstrapResult:
    """Import V2 raw_text and V3 article_text into `conn`. Never writes to V2/V3."""
    result = BootstrapResult()
    v3 = db.connect_readonly(paths.v3_db) if paths.v3_db.is_file() else None
    try:
        fingerprint = _fingerprint(paths, v3)
        if not force and db.get_fingerprint(conn, STAGE) == fingerprint:
            result.skipped_stage = True
            return result

        sources = _collect_sources(paths, v3, result)
        book_titles, article_titles = _book_titles(paths), _article_titles(paths)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        for i, sha in enumerate(sorted(sources), 1):
            src = sources[sha]
            doi = doi_from_v3_file_id(src.v3_file_id) if src.v3_file_id else None
            kind = provisional_kind(doi, src.v2_path is not None, src.v3_page_count)
            preferred, other = (book_titles, article_titles) if kind == "book" else (article_titles, book_titles)
            text = _read_text(src, v3)
            meta = {
                "doc_id": sha,
                "kind": kind,
                "title": preferred.get(sha) or other.get(sha),
                "doi": doi,
                "page_count": src.v3_page_count,
                # Where the PDF lives (or will, for books moved out in batches).
                "source_path": paths.rel((paths.articles_dir if src.v3_file_id else paths.books_dir) / f"{sha}.pdf"),
                "text_status": _text_status(text),
                "sources": [
                    *([("v2", paths.rel(src.v2_path))] if src.v2_path else []),
                    *([("v3", src.v3_file_id)] if src.v3_file_id else []),
                ],
            }
            _upsert(conn, meta, text, now, result)
            if i % COMMIT_EVERY == 0:
                conn.commit()
                if progress:
                    progress(i, len(sources))

        db.set_fingerprint(conn, STAGE, fingerprint)
        conn.commit()
        if progress:
            progress(len(sources), len(sources))
        return result
    finally:
        if v3 is not None:
            v3.close()


def corpus_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """The M0 report: counts the plan only estimated."""
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    return {
        "documents": q("SELECT count(*) FROM documents"),
        "books": q("SELECT count(*) FROM documents WHERE kind = 'book'"),
        "articles": q("SELECT count(*) FROM documents WHERE kind = 'article'"),
        "in_v2": q("SELECT count(*) FROM doc_sources WHERE corpus = 'v2'"),
        "in_v3": q("SELECT count(*) FROM doc_sources WHERE corpus = 'v3'"),
        "overlap_v2_v3": q("SELECT count(*) FROM (SELECT doc_id FROM doc_sources GROUP BY doc_id HAVING count(*) = 2)"),
        "v3_without_doi": q("SELECT count(*) FROM doc_sources WHERE corpus = 'v3' AND ref LIKE 'sha256:%'"),
        "untitled": q("SELECT count(*) FROM documents WHERE title IS NULL"),
        "empty_text": q("SELECT count(*) FROM documents WHERE text_status = 'empty'"),
        "chunks": q("SELECT count(*) FROM chunks"),
        "book_chunks": q("SELECT count(*) FROM chunks JOIN documents USING(doc_id) WHERE kind = 'book'"),
        "article_chunks": q("SELECT count(*) FROM chunks JOIN documents USING(doc_id) WHERE kind = 'article'"),
    }
