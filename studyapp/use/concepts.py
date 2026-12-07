"""A concept's documents, for concept pages and notes (docs/architecture.md L4).

The owner's verdicts apply when reading, as in review.tags_of: a rejected tag
hides the document, an accepted one lists it even without a machine tag.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass
class ConceptDoc:
    doc_id: str
    kind: str
    title: str | None
    score: float | None       # None: author keyword or owner-accepted, no machine score
    origin: str               # author | inferred | owner
    first_page: int | None
    via_narrower: bool        # inherited from a narrower concept (no chunk of its own)


def concept_documents(conn: sqlite3.Connection, concept_id: int, kind: str, top: int = 20) -> list[ConceptDoc]:
    """`kind`'s documents about the concept: author keywords first, then the
    tagger's documents by score, then the owner's accepted ones."""
    rejected = {d for (d,) in conn.execute(
        "SELECT doc_id FROM tag_review WHERE concept_id = ? AND verdict = 'reject'", (concept_id,))}
    rows = conn.execute(
        "SELECT t.doc_id, d.kind, d.title, t.score, t.origin, ch.page_start, coalesce(t.n_chunks, 0) = 0 "
        "FROM doc_concepts t JOIN documents d USING (doc_id) "
        "LEFT JOIN chunks ch ON ch.doc_id = t.doc_id AND ch.seq = t.first_chunk "
        "WHERE t.concept_id = ? AND d.kind = ? "
        "ORDER BY t.origin = 'author' DESC, t.score DESC, t.doc_id", (concept_id, kind)).fetchall()
    out: list[ConceptDoc] = []
    seen: set[str] = set()
    for doc_id, k, title, score, origin, page, inherited in rows:
        if doc_id in rejected or doc_id in seen:
            continue
        seen.add(doc_id)
        out.append(ConceptDoc(doc_id, k, title, None if origin == "author" else score, origin, page,
                              bool(inherited) and origin == "inferred"))
        if len(out) >= top:
            return out
    for doc_id, k, title in conn.execute(
            "SELECT r.doc_id, d.kind, d.title FROM tag_review r JOIN documents d USING (doc_id) "
            "WHERE r.concept_id = ? AND r.verdict = 'accept' AND d.kind = ? ORDER BY r.doc_id", (concept_id, kind)):
        if doc_id not in seen and len(out) < top:
            seen.add(doc_id)
            out.append(ConceptDoc(doc_id, k, title, None, "owner", None, False))
    return out


def concept_doc_counts(conn: sqlite3.Connection) -> dict[int, tuple[int, int]]:
    """concept -> (books, articles) tagged with it, before owner verdicts."""
    out: dict[int, list[int]] = {}
    for cid, kind, n in conn.execute(
            "SELECT t.concept_id, d.kind, count(DISTINCT t.doc_id) FROM doc_concepts t JOIN documents d USING (doc_id) "
            "GROUP BY t.concept_id, d.kind"):
        out.setdefault(cid, [0, 0])[0 if kind == "book" else 1] = n
    return {c: (b, a) for c, (b, a) in out.items()}
