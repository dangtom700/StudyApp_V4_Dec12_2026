"""DOIs not found on page 1: learned from a Crossref title match, or set by the owner.

Ingest takes a document's DOI from page 1's text only (ingest/pdf.py). Classic papers
print none (Kluwer 1997-2001: their DOIs were assigned later), some journals print it
on the last pages (Science Advances), and arXiv PDFs have none. Such a paper, once
downloaded, stayed on the acquisition list, which drops a paper only when a library
document holds its DOI.

`doc_doi` (schema v18) records the DOIs from elsewhere. The effective DOI, copied into
documents.doi so that every reader of that column sees it, is by precedence:

1. an owner row: its DOI, or NULL for "this document has no DOI";
2. the page-1 DOI;
3. a crossref-title row.

Ingest applies it after every re-extraction (it rewrites documents.doi from page 1).
"""
from __future__ import annotations

import sqlite3

DoiRow = tuple[str | None, str]       # (doi, source)


def doi_rows(conn: sqlite3.Connection) -> dict[str, DoiRow]:
    """Every doc_doi row by doc_id; {} on a database from before v18 (read-only commands)."""
    try:
        return {d: (doi, src) for d, doi, src in conn.execute("SELECT doc_id, doi, source FROM doc_doi")}
    except sqlite3.OperationalError:
        return {}


def effective_doi(page1: str | None, row: DoiRow | None) -> str | None:
    if row and row[1] == "owner":
        return row[0]
    return page1 or (row[0] if row else None)
