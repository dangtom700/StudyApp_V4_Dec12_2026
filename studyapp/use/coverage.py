"""Concept coverage: where the library is thin (`studyapp coverage`; vault note: use/export_reports.py).

For every active concept: how many books and articles are tagged with it, how
many treat it substantively, how many chunks carry it, and how good its
definition is. Concepts are ranked by `gap`: demand (how many articles'
authors chose it as a keyword) against supply (books, and articles in which
the tagger found it, that treat it substantively). The keyword articles
themselves are left out of the supply: they are where the demand comes from,
so a concept known only from its own keyword articles is exactly a thin one.

A document is substantive for a concept when it has it as an author keyword,
when the tagger found it in at least SUBSTANTIVE_CHUNKS of its chunks, when
the owner accepted the tag, or when it is substantive for a narrower concept
(the tags a broad concept inherits; see _inherit). With ~550k inferred tags, counting every tagged
document would make nearly every concept look covered. The owner's verdicts
apply when reading, as on concept pages (use/concepts.py): a rejected tag
removes the document. Only reads: safe while a stage runs.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass

from studyapp.vocab.define import WEAK_MINED

SUBSTANTIVE_CHUNKS = 3
FOUND_WEIGHT = 0.5         # a tagged article counts half a book as supply
FLAGS = ("wiki-only", "no-definition", "no-book", "few-sources")
FEW_SOURCES = 2            # substantive documents at most this many: few-sources


@dataclass
class ConceptCoverage:
    concept_id: int
    label: str                 # pref_label
    source: str                # article | wikipedia | manual
    demand: int                # articles whose authors chose it as a keyword (concepts.support)
    books: int                 # documents tagged with it, per kind
    articles: int
    sub_books: int             # ... that treat it substantively
    sub_articles: int
    found_articles: int        # substantive articles without it as their own keyword (the supply side)
    chunks: int                # chunks the tagger tagged with it
    definition: str | None     # the primary definition's source: manual | mined | wikipedia
    mined_score: float | None  # the best mined definition's score
    gap: float                 # demand against supply: higher is thinner
    flags: tuple[str, ...]


def _gap(demand: int, sub_books: int, found_articles: int) -> float:
    return math.log1p(demand) - math.log1p(sub_books + FOUND_WEIGHT * found_articles)


def _inherit(conn: sqlite3.Connection, docs: dict[int, dict[str, tuple[str, bool, bool]]]) -> None:
    """A tag a document holds for a broad concept is substantive when the
    document is substantive for a narrower one, at any depth: the rollup
    gives a broad concept like "observer" most of its documents by
    inheritance (n_chunks 0), and a book on sliding mode observers does
    cover it. The hierarchy may hold a cycle: each walk visits a concept once."""
    narrower: dict[int, list[int]] = {}
    for src, dst in conn.execute("SELECT src, dst FROM concept_relations WHERE rel = 'broader'"):
        narrower.setdefault(dst, []).append(src)
    direct = {cid: {d for d, (_, _, s) in held.items() if s} for cid, held in docs.items()}
    for cid, held in docs.items():
        weak = {d for d, (_, _, s) in held.items() if not s}
        if not weak or cid not in narrower:
            continue
        seen, stack, covered = {cid}, list(narrower[cid]), set()
        while stack and weak - covered:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            covered |= weak & direct.get(n, set())
            stack.extend(narrower.get(n, ()))
        for d in covered:
            kind, author, _ = held[d]
            held[d] = (kind, author, True)


def coverage(conn: sqlite3.Connection) -> list[ConceptCoverage]:
    """Every active concept, thinnest first."""
    verdict = {(d, c): v for d, c, v in conn.execute("SELECT doc_id, concept_id, verdict FROM tag_review")}
    # concept -> doc -> (kind, author keyword?, substantive?)
    docs: dict[int, dict[str, tuple[str, bool, bool]]] = {}
    for cid, doc_id, kind, author, n in conn.execute(
            "SELECT t.concept_id, t.doc_id, d.kind, max(t.origin = 'author'), max(coalesce(t.n_chunks, 0)) "
            "FROM doc_concepts t JOIN documents d USING (doc_id) GROUP BY t.concept_id, t.doc_id"):
        if verdict.get((doc_id, cid)) != "reject":
            docs.setdefault(cid, {})[doc_id] = (kind, bool(author), bool(author) or n >= SUBSTANTIVE_CHUNKS)
    for doc_id, cid, kind in conn.execute(
            "SELECT r.doc_id, r.concept_id, d.kind FROM tag_review r JOIN documents d USING (doc_id) "
            "WHERE r.verdict = 'accept'"):
        held = docs.setdefault(cid, {}).get(doc_id)
        docs[cid][doc_id] = (kind, bool(held and held[1]), True)
    _inherit(conn, docs)
    chunks = dict(conn.execute("SELECT concept_id, count(*) FROM chunk_concepts GROUP BY concept_id"))
    primary = dict(conn.execute("SELECT concept_id, source_kind FROM concept_definitions WHERE is_primary = 1"))
    mined = dict(conn.execute(
        "SELECT concept_id, max(score) FROM concept_definitions WHERE source_kind = 'mined' GROUP BY concept_id"))
    manual = {c for (c,) in conn.execute("SELECT concept_id FROM concept_definitions WHERE source_kind = 'manual'")}
    wiki = {c for (c,) in conn.execute("SELECT concept_id FROM concept_definitions WHERE source_kind = 'wikipedia'")}

    out: list[ConceptCoverage] = []
    for cid, label, source, demand in conn.execute(
            "SELECT concept_id, pref_label, source, support FROM concepts WHERE status = 'active'"):
        held = docs.get(cid, {}).values()
        books = sum(1 for k, _, _ in held if k == "book")
        sub_books = sum(1 for k, _, s in held if k == "book" and s)
        sub_articles = sum(1 for k, _, s in held if k == "article" and s)
        found = sum(1 for k, a, s in held if k == "article" and s and not a)
        good = cid in manual or (mined.get(cid) or 0.0) >= WEAK_MINED
        flags = []
        if not good:
            flags.append("wiki-only" if cid in wiki else "no-definition")
        if sub_books == 0:
            flags.append("no-book")
        if sub_books + sub_articles <= FEW_SOURCES:
            flags.append("few-sources")
        out.append(ConceptCoverage(
            cid, label, source, demand or 0, books, len(held) - books, sub_books, sub_articles, found,
            chunks.get(cid, 0), primary.get(cid), mined.get(cid), _gap(demand or 0, sub_books, found), tuple(flags)))
    out.sort(key=lambda c: (-c.gap, -c.demand, c.label))
    return out
