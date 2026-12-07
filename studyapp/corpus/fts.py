"""Full-text index over chunk text (docs/architecture.md L1 "FTS5"; `studyapp fts`).

chunks_fts is contentless: it stores postings only, and a hit's text is read
back from doc_text by the chunk's character offsets. rowid = chunk_id.

Incremental per document (stage_state 'fts', marked with db.chunk_key and
FTS_VERSION). Re-extraction gives a document's chunks new ids even when its
text is unchanged; ingested_at in the marker makes such a document be
re-indexed. Rows whose chunk no longer exists are deleted first; that also
covers removed documents.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from studyapp import db

STAGE = "fts"
FTS_VERSION = 1      # part of the stage marker: bump to re-index every document


@dataclass
class FtsResult:
    indexed: int = 0         # documents (re)indexed
    chunks: int = 0
    unchanged: int = 0
    purged: int = 0          # rows of chunks that no longer exist


def _marker(sha: str, ingested_at: str) -> str:
    return f"{db.chunk_key(sha, ingested_at)}/v{FTS_VERSION}"


def build_fts(conn: sqlite3.Connection, *, force: bool = False, progress=None) -> FtsResult:
    result = FtsResult()
    if force:
        with conn:
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('delete-all')")
            conn.execute("DELETE FROM stage_state WHERE stage = ?", (STAGE,))
    with conn:
        result.purged = conn.execute(
            "DELETE FROM chunks_fts WHERE rowid NOT IN (SELECT chunk_id FROM chunks)").rowcount
    rows = conn.execute(
        "SELECT d.doc_id, t.text_sha256, d.ingested_at, s.text_sha256 FROM documents d JOIN doc_text t USING (doc_id) "
        "LEFT JOIN stage_state s ON s.doc_id = d.doc_id AND s.stage = ? "
        "WHERE d.text_status = 'ok' ORDER BY d.doc_id", (STAGE,)).fetchall()
    todo = []
    for doc_id, sha, ingested_at, done in rows:
        marker = _marker(sha, ingested_at)
        if done == marker:
            result.unchanged += 1
        else:
            todo.append((doc_id, marker))
    for i, (doc_id, marker) in enumerate(todo, 1):
        (text,) = conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()
        chunks = conn.execute("SELECT chunk_id, char_start, char_end FROM chunks WHERE doc_id = ? ORDER BY seq",
                              (doc_id,)).fetchall()
        with conn:                                   # one transaction per document
            conn.executemany("DELETE FROM chunks_fts WHERE rowid = ?", [(cid,) for cid, _, _ in chunks])
            conn.executemany("INSERT INTO chunks_fts(rowid, text) VALUES (?, ?)",
                             [(cid, text[a:b].replace("\f", "\n")) for cid, a, b in chunks])
            conn.execute("INSERT INTO stage_state(doc_id, stage, text_sha256) VALUES (?,?,?) "
                         "ON CONFLICT(doc_id, stage) DO UPDATE SET text_sha256 = excluded.text_sha256",
                         (doc_id, STAGE, marker))
        result.indexed += 1
        result.chunks += len(chunks)
        if progress and (i % 200 == 0 or i == len(todo)):
            progress(i, len(todo))
    if result.indexed > 200:
        with conn:
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('optimize')")
    return result


def fts_ready(conn: sqlite3.Connection) -> tuple[int, int]:
    """(documents indexed for search, documents with text)."""
    done = conn.execute("SELECT count(*) FROM stage_state WHERE stage = ?", (STAGE,)).fetchone()[0]
    total = conn.execute("SELECT count(*) FROM documents WHERE text_status = 'ok'").fetchone()[0]
    return done, total
