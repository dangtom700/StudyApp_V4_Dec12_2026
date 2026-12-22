"""Titles from the PDF itself, where the download name gives none or a cut one.

A document's title normally comes from its download name (file_names).

Articles (fill_article_titles): ScienceDirect download names cut the title at
~50-60 characters. The PDF's Title field completes it when it agrees with the
name; see fill_article_titles.

Documents with no name at all (fill_missing_titles): 331 books had none, their
hashes are in no name map. For those, in order:

  1. pdf-metadata  the PDF's own Title field. Publishers fill it reliably
                   (324 of the 331, all correct on inspection). CRC Press
                   writes the subtitle after "; ", shown here as ": ".
  2. first-page    the opening short lines of the text (a cover or title
                   page): lower confidence, and the only choice for V2
                   fallback text, which has no PDF.

Results are kept in derived_titles, which names.titles() falls back to, so a
re-extraction or refresh_titles() keeps them; a real download name, recorded
later, still wins, unless it is a cut ScienceDirect name the derived title
completes.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from studyapp.config import Paths
from studyapp.ingest.identity import clean_title, completes, download_title, is_sha256
from studyapp.ingest.names import owner_titles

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


ARTICLE_TITLES_STAGE = "article-title"
ARTICLE_TITLES_VERSION = 1      # part of the stage marker: bump to re-read every article


@dataclass
class ArticleTitleResult:
    completed: list[tuple[str, str, str]] = field(default_factory=list)   # (doc_id, download name, full title)
    no_metadata: int = 0           # no usable Title field: the download name stays
    disagree: list[tuple[str, str, str]] = field(default_factory=list)    # (doc_id, name, metadata title)
    unchanged: int = 0             # read before, text unchanged
    missing_pdf: int = 0           # PDF not in the articles folder: skipped, title left as it is


def fill_article_titles(conn: sqlite3.Connection, paths: Paths, *, force: bool = False, dry_run: bool = False,
                        progress=None) -> ArticleTitleResult:
    """Full titles for articles whose download name cuts the title off.

    ScienceDirect names keep ~50-60 characters of the title. The PDF's Title
    field holds it in full (96% of a 300-article sample, all agreeing with
    their names). A metadata title is used only when it completes the name
    (identity.completes); then it goes to derived_titles, which names.titles()
    prefers over the cut name. Incremental: each article is read once per
    doc_text hash (stage_state 'article-title')."""
    result = ArticleTitleResult()
    owned = owner_titles(conn)                  # the owner's title stays whatever the PDF says
    names: dict[str, str] = {}
    for doc_id, name in conn.execute("SELECT doc_id, name FROM file_names WHERE source = 'articles' ORDER BY doc_id, seq"):
        names.setdefault(doc_id, clean_title(name))
    rows = conn.execute(
        "SELECT d.doc_id, coalesce(t.text_sha256, ''), s.text_sha256 FROM documents d "
        "LEFT JOIN doc_text t USING (doc_id) "
        "LEFT JOIN stage_state s ON s.doc_id = d.doc_id AND s.stage = ? "
        "WHERE d.kind = 'article' ORDER BY d.doc_id", (ARTICLE_TITLES_STAGE,)).fetchall()
    todo = []
    for doc_id, sha, done in rows:
        name = names.get(doc_id)
        if name is None or download_title(name) is None:
            continue
        marker = f"{sha}/v{ARTICLE_TITLES_VERSION}"
        if not force and done == marker:
            result.unchanged += 1
        else:
            todo.append((doc_id, name, marker))
    for i, (doc_id, name, marker) in enumerate(todo, 1):
        path = paths.articles_dir / f"{doc_id}.pdf"
        if not path.is_file():
            # Moved, or another machine: nothing to read, so nothing to change;
            # no marker either, so the next run with the PDF present reads it.
            result.missing_pdf += 1
            continue
        meta = _pdf_meta_title(path)
        full = meta if meta and completes(name, meta) else None
        if full:
            result.completed.append((doc_id, name, full))
        elif meta:
            result.disagree.append((doc_id, name, meta))
        else:
            result.no_metadata += 1
        if not dry_run:
            if full:
                conn.execute("INSERT INTO derived_titles(doc_id, title, source) VALUES (?, ?, 'pdf-metadata') "
                             "ON CONFLICT(doc_id) DO UPDATE SET title = excluded.title, source = excluded.source",
                             (doc_id, full))
            else:                        # a full title found earlier no longer agrees (--force): back to the name
                conn.execute("DELETE FROM derived_titles WHERE doc_id = ?", (doc_id,))
            conn.execute("UPDATE documents SET title = ? WHERE doc_id = ?", (owned.get(doc_id) or full or name, doc_id))
            conn.execute("INSERT INTO stage_state(doc_id, stage, text_sha256) VALUES (?, ?, ?) "
                         "ON CONFLICT(doc_id, stage) DO UPDATE SET text_sha256 = excluded.text_sha256",
                         (doc_id, ARTICLE_TITLES_STAGE, marker))
            conn.commit()
        if progress and (i % 500 == 0 or i == len(todo)):
            progress(i, len(todo))
    return result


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
