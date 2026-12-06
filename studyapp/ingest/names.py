"""Original download names: the V2/V3 name maps, kept in V4's database.

books/_original_names.json  {sha256: [name, ...]}   (outside V2; stays)
V3 data/article_hashes.json {sha256: name}          (deleted with V3)

Importing is additive and idempotent: once V3 is gone its map is simply
missing, and the names already imported stay.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from studyapp.config import Paths
from studyapp.ingest.identity import clean_title, completes


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def import_name_maps(conn: sqlite3.Connection, paths: Paths) -> int:
    """Copy both name maps into file_names. Returns rows added."""
    rows = []
    for sha, names in _load(paths.book_names).items():
        rows += [(sha.lower(), "books", seq, name) for seq, name in enumerate(names)]
    for sha, name in _load(paths.article_names).items():
        rows.append((sha.lower(), "articles", 0, name))
    before = conn.total_changes
    conn.executemany(
        "INSERT OR IGNORE INTO file_names(doc_id, source, seq, name) VALUES (?,?,?,?)", rows
    )
    return conn.total_changes - before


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
    return result
