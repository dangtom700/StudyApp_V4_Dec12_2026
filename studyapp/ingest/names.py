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
from studyapp.ingest.identity import clean_title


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


def titles(conn: sqlite3.Connection, prefer: str) -> dict[str, str]:
    """{doc_id: title}: the first name from the `prefer` map ('books' or
    'articles'), falling back to the other one."""
    result: dict[str, str] = {}
    rows = conn.execute(
        "SELECT doc_id, name FROM file_names ORDER BY doc_id, source = ? DESC, seq", (prefer,)
    )
    for doc_id, name in rows:
        result.setdefault(doc_id, clean_title(name))
    return result
