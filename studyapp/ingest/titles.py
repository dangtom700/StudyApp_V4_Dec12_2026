"""Titles for documents with no recorded download name.

A document's title normally comes from its download name (file_names). 331
books had none: their hashes are in no name map. For those, in order:

  1. pdf-metadata  the PDF's own Title field. Publishers fill it reliably
                   (324 of the 331, all correct on inspection). CRC Press
                   writes the subtitle after "; ", shown here as ": ".
  2. first-page    the opening short lines of the text (a cover or title
                   page): lower confidence, and the only choice for V2
                   fallback text, which has no PDF.

Results are kept in derived_titles, which names.titles() falls back to, so a
re-extraction or refresh_titles() keeps them; a real download name, recorded
later, still wins.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from studyapp.config import Paths
from studyapp.ingest.identity import is_sha256

TITLE_MAX = 250
_JUNK_RE = re.compile(r"(?i)untitled|microsoft (?:word|powerpoint)|^word - |\.(?:docx?|pdf|indd|qxd|tex|dvi)\b"
                      r"|^(?:cover|title|document|book|pdf)\d*$|^layout \d")
_WS_RE = re.compile(r"\s+")
_SMALL_WORDS = frozenset("a an and as at by for from in into of on or the to with via".split())


def clean_meta_title(raw: str | None) -> str | None:
    """A PDF Title field fit to show, or None if it is empty or a placeholder."""
    title = _WS_RE.sub(" ", (raw or "").replace("\x00", "")).strip().strip(".")
    title = title.replace(" ; ", ": ").replace("; ", ": ")
    if not 3 <= len(title) <= TITLE_MAX or not re.search(r"[A-Za-z]{2}", title):
        return None
    if _JUNK_RE.search(title) or is_sha256(title.lower()):
        return None
    return title


def _title_case(text: str) -> str:
    words = text.lower().split(" ")
    return " ".join(w if i and w in _SMALL_WORDS else w[:1].upper() + w[1:] for i, w in enumerate(words))


def first_page_title(text: str) -> str | None:
    """The opening run of short lines (a cover's title), e.g.
    'HEAT TRANSFER\\nENHANCEMENT\\nAND ENERGY\\nCONSERVATION' -> 'Heat Transfer
    Enhancement and Energy Conservation'. Stops at a long line, a sentence,
    or a blank line; skips a 'Cover: ...' credit line."""
    lines: list[str] = []
    for raw in text[:3000].replace("\f", "\n\n").split("\n"):    # a page break ends a title too
        line = _WS_RE.sub(" ", raw).strip()
        if not line:
            if lines:
                break
            continue
        if not lines and line.lower().startswith("cover:"):
            continue
        if len(line) > 70 or (lines and line.endswith(".")):
            break
        lines.append(line)
        if len(lines) == 4:
            break
    title = " ".join(lines).strip(" .,:;")
    if len(title) < 3 or not re.search(r"[A-Za-z]{2}", title):
        return None
    letters = [ch for ch in title if ch.isalpha()]
    if letters and all(ch.isupper() for ch in letters):
        title = _title_case(title)
    return title[:TITLE_MAX]


def _pdf_path(paths: Paths, doc_id: str, source_path: str | None) -> Path | None:
    folders = ([paths.articles_dir] if (source_path or "").startswith("articles/")
               else [paths.books_dir, *([paths.book_archive_dir] if paths.book_archive_dir else [])])
    return next((f / f"{doc_id}.pdf" for f in folders if (f / f"{doc_id}.pdf").is_file()), None)


def _pdf_meta_title(path: Path) -> str | None:
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)
    try:
        with pymupdf.open(path) as doc:
            return clean_meta_title((doc.metadata or {}).get("title"))
    except Exception:  # noqa: BLE001 -- an unreadable file just has no metadata title
        return None


@dataclass
class TitleResult:
    filled: list[tuple[str, str, str]] = field(default_factory=list)   # (doc_id, source, title)
    unresolved: list[str] = field(default_factory=list)


def fill_missing_titles(conn: sqlite3.Connection, paths: Paths, *, dry_run: bool = False) -> TitleResult:
    """Derive a title for every document that has none."""
    result = TitleResult()
    rows = conn.execute("SELECT doc_id, source_path FROM documents WHERE title IS NULL ORDER BY doc_id").fetchall()
    for doc_id, source_path in rows:
        source, title = "pdf-metadata", None
        path = _pdf_path(paths, doc_id, source_path)
        if path is not None:
            title = _pdf_meta_title(path)
        if title is None:
            source = "first-page"
            row = conn.execute("SELECT substr(text, 1, 3000) FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()
            title = first_page_title(row[0]) if row else None
        if title is None:
            result.unresolved.append(doc_id)
            continue
        result.filled.append((doc_id, source, title))
        if not dry_run:
            conn.execute("INSERT INTO derived_titles(doc_id, title, source) VALUES (?,?,?) "
                         "ON CONFLICT(doc_id) DO UPDATE SET title = excluded.title, source = excluded.source",
                         (doc_id, title, source))
            conn.execute("UPDATE documents SET title = ? WHERE doc_id = ?", (title, doc_id))
            conn.commit()
    return result
