"""Corpus counts: the M0 report, and a health check after each ingest."""
from __future__ import annotations

import sqlite3


def corpus_counts(conn: sqlite3.Connection) -> dict[str, int]:
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    return {
        "documents": q("SELECT count(*) FROM documents"),
        "books": q("SELECT count(*) FROM documents WHERE kind = 'book'"),
        "articles": q("SELECT count(*) FROM documents WHERE kind = 'article'"),
        "text_from_pdf": q("SELECT count(*) FROM documents WHERE text_source = 'pdf'"),
        "text_from_v2": q("SELECT count(*) FROM documents WHERE text_source = 'v2'"),
        "text_from_v3": q("SELECT count(*) FROM documents WHERE text_source = 'v3'"),
        "articles_no_doi": q("SELECT count(*) FROM documents WHERE kind = 'article' AND doi IS NULL"),
        "untitled": q("SELECT count(*) FROM documents WHERE title IS NULL"),
        "empty_text": q("SELECT count(*) FROM documents WHERE text_status = 'empty'"),
        "pages": q("SELECT count(*) FROM pages"),
        "chunks": q("SELECT count(*) FROM chunks"),
        "chunks_with_pages": q("SELECT count(*) FROM chunks WHERE page_start IS NOT NULL"),
        "book_chunks": q("SELECT count(*) FROM chunks JOIN documents USING(doc_id) WHERE kind = 'book'"),
        "article_chunks": q("SELECT count(*) FROM chunks JOIN documents USING(doc_id) WHERE kind = 'article'"),
        "overlap_v2_v3": q("SELECT count(*) FROM (SELECT doc_id FROM doc_sources GROUP BY doc_id HAVING count(*) = 2)"),
        # Files kept out as retracted (prep/retraction.py): removed from the library or refused at `add`.
        "kept_out_retracted": q("SELECT count(DISTINCT doc_id) FROM retractions")
        if q("SELECT count(*) FROM sqlite_master WHERE name = 'retractions'") else 0,
    }
