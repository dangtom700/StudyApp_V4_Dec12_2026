"""Original download names, kept in V4's database (file_names).

books/_original_names.json     {sha256: [name, ...]}   read on every ingest
legacy/article_hashes.json     {sha256: name}          V3's map, imported once by
                                                       `studyapp import-legacy`
New downloads get their name from `studyapp hash`. Importing is additive and
idempotent: a map that is gone leaves the names already imported in place.

A title the owner set (`meta --title`, table doc_title) wins over every name.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from studyapp.config import Paths
from studyapp.ingest.identity import clean_title, completes


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _insert(conn: sqlite3.Connection, rows: list[tuple[str, str, int, str]]) -> int:
    before = conn.total_changes
    conn.executemany("INSERT OR IGNORE INTO file_names(doc_id, source, seq, name) VALUES (?,?,?,?)", rows)
    return conn.total_changes - before


def import_name_maps(conn: sqlite3.Connection, paths: Paths) -> int:
    """Copy the book name map into file_names. Returns rows added."""
    return _insert(conn, [(sha.lower(), "books", seq, name)
                          for sha, names in _load(paths.book_names).items() for seq, name in enumerate(names)])


def import_article_names(conn: sqlite3.Connection, path: Path | None) -> int:
    """Copy V3's article name map ({sha256: name}) into file_names. Returns rows added."""
    return _insert(conn, [(sha.lower(), "articles", 0, name) for sha, name in _load(path).items()]) if path else 0


def refresh_titles(conn: sqlite3.Connection) -> int:
    """Re-derive every document's title from file_names (books prefer the book
    map, articles the article map), so a new name or a better clean_title()
    reaches documents that are not re-extracted. Returns titles changed."""
    by_source = {"book": titles(conn, prefer="books"), "article": titles(conn, prefer="articles")}
    changes = [
        (new, doc_id)
        for doc_id, kind, old in conn.execute("SELECT doc_id, kind, title FROM documents").fetchall()
        if (new := by_source[kind].get(doc_id)) is not None and new != old
    ]
    conn.executemany("UPDATE documents SET title = ? WHERE doc_id = ?", changes)
    conn.commit()
    return len(changes)


def titles(conn: sqlite3.Connection, prefer: str) -> dict[str, str]:
    """{doc_id: title}: the first name from the `prefer` map ('books' or
    'articles'), falling back to the other one, then to a title derived from
    the PDF itself (derived_titles, `studyapp titles`) for documents with no
    recorded name. A recorded name wins over a derived title, except a
    ScienceDirect download name, which cuts the title off: the derived title
    replaces it when it is that title in full (identity.completes)."""
    result: dict[str, str] = {}
    rows = conn.execute(
        "SELECT doc_id, name FROM file_names ORDER BY doc_id, source = ? DESC, seq", (prefer,)
    )
    for doc_id, name in rows:
        result.setdefault(doc_id, clean_title(name))
    for doc_id, title in conn.execute("SELECT doc_id, title FROM derived_titles"):
        name = result.get(doc_id)
        if name is None or completes(name, title):
            result[doc_id] = title
    result.update(owner_titles(conn))           # the owner's word is last
    return result


def owner_titles(conn: sqlite3.Connection) -> dict[str, str]:
    """{doc_id: title} the owner set (`meta --title`). Empty before the v21 schema."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'doc_title'").fetchone():
        return {}
    return dict(conn.execute("SELECT doc_id, title FROM doc_title"))


def set_owner_title(conn: sqlite3.Connection, doc_id: str, value: str) -> str | None:
    """Set a document's title (owner data, kept by every rebuild), or "reset" to go back
    to the one derived from its download name or PDF. Returns the title now in effect.
    Raises ValueError for an empty title. Commits."""
    title = " ".join(value.split())
    if not title:
        raise ValueError("an empty title")
    if title.lower() == "reset":
        conn.execute("DELETE FROM doc_title WHERE doc_id = ?", (doc_id,))
        kind = conn.execute("SELECT kind FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        title = titles(conn, prefer="books" if kind and kind[0] == "book" else "articles").get(doc_id)
    else:
        conn.execute("INSERT INTO doc_title(doc_id, title, at) VALUES (?, ?, ?) ON CONFLICT(doc_id) DO UPDATE "
                     "SET title = excluded.title, at = excluded.at",
                     (doc_id, title, datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.execute("UPDATE documents SET title = ? WHERE doc_id = ?", (title, doc_id))
    conn.commit()
    return title
