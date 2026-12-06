"""Recommendations from a document you have (ARCHITECTURE.md L4; `studyapp recommend`).

1. Candidates and their signals:
   - text: cosine of the document vectors (the `query` index), scaled by the
     best candidate's, so it shares a range with the others;
   - concepts: the IDF weight (concept_stats) of the seed's top concepts that
     the candidate also has, as a share of the seed's total;
   - citation: one cites the other, within the library.
2. Blend: W_TEXT·text + W_CONCEPTS·concepts + W_CITES·citation, times
   (1 + RATING_STEP·(rating - 3)) for documents the owner rated (user_meta).
3. MMR re-ranking over the best POOL candidates, so ten near-identical
   handbooks don't fill the list; documents marked read are skipped.
4. Each result says why: shared concepts, the citation, the text similarity.

Tags are not spread along similarity edges (V2's expand_degree): only each
document's own tags are compared. Near-copies (text cosine >= DUPLICATE_COS)
are listed apart, as possible duplicates, never recommended.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

import numpy as np

from studyapp.use.query import Index

W_TEXT, W_CONCEPTS, W_CITES = 0.5, 0.35, 0.15
RATING_STEP = 0.1
SEED_CONCEPTS = 20
POOL = 100
TEXT_CANDIDATES = 500      # nearest documents by text considered (almost every document shares a word)
MMR_LAMBDA = 0.7
DUPLICATE_COS = 0.98


@dataclass
class Rec:
    doc_id: str
    kind: str
    title: str | None
    score: float
    text: float               # raw cosine
    concepts: float           # weighted share of the seed's concepts
    citation: str | None      # "the seed cites it" | "it cites the seed" | "they cite each other"
    shared: list[str] = field(default_factory=list)    # shared concept labels, heaviest first


@dataclass
class Recommendations:
    seed: str
    recs: list[Rec]
    duplicates: list[tuple[str, str | None, float]]    # (doc_id, title, cosine)
    seed_concepts: list[str]


def _seed_concepts(conn: sqlite3.Connection, doc_id: str) -> dict[int, tuple[str, float]]:
    """The seed's top concepts with their IDF weights: author keywords first,
    then its own inferred tags by score x weight (not inherited ones)."""
    out: dict[int, tuple[str, float]] = {}
    for cid, label, weight in conn.execute(
            "SELECT t.concept_id, c.pref_label, coalesce(s.weight, 1.0) FROM doc_concepts t "
            "JOIN concepts c USING (concept_id) LEFT JOIN concept_stats s USING (concept_id) "
            "WHERE t.doc_id = ? AND c.status = 'active' AND (t.origin = 'author' OR t.n_chunks > 0) "
            "AND NOT EXISTS (SELECT 1 FROM tag_review r WHERE r.doc_id = t.doc_id AND r.concept_id = t.concept_id "
            "                AND r.verdict = 'reject') "
            "ORDER BY t.origin = 'author' DESC, t.score * coalesce(s.weight, 1.0) DESC", (doc_id,)):
        if cid not in out:
            out[cid] = (label, weight)
        if len(out) >= SEED_CONCEPTS:
            break
    return out


def _concept_overlap(conn: sqlite3.Connection, seed: dict[int, tuple[str, float]]) -> dict[str, list[int]]:
    if not seed:
        return {}
    ids = list(seed)
    marks = ",".join("?" * len(ids))
    rejected = set(conn.execute(f"SELECT doc_id, concept_id FROM tag_review WHERE verdict = 'reject' "
                                f"AND concept_id IN ({marks})", ids))
    shared: dict[str, set[int]] = {}
    for doc_id, cid in conn.execute(
            f"SELECT doc_id, concept_id FROM doc_concepts WHERE concept_id IN ({marks}) "
            "AND (origin = 'author' OR n_chunks > 0)", ids):
        if (doc_id, cid) not in rejected:
            shared.setdefault(doc_id, set()).add(cid)
    return {d: list(c) for d, c in shared.items()}


def _citations(conn: sqlite3.Connection, doc_id: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for (d,) in conn.execute("SELECT DISTINCT d.doc_id FROM citations c JOIN documents d ON lower(d.doi) = c.cited_doi "
                             "WHERE c.src_doc = ?", (doc_id,)):
        out[d] = "the seed cites it"
    for (d,) in conn.execute("SELECT DISTINCT c.src_doc FROM citations c JOIN documents s ON lower(s.doi) = c.cited_doi "
                             "WHERE s.doc_id = ?", (doc_id,)):
        out[d] = "they cite each other" if d in out else "it cites the seed"
    out.pop(doc_id, None)
    return out


def recommend(conn: sqlite3.Connection, index: Index | None, doc_id: str, *, top: int = 10,
              kind: str | None = None, include_read: bool = False,
              docs: dict[str, tuple[str, str | None]] | None = None,
              row_of: dict[str, int] | None = None) -> Recommendations:
    """`docs` (doc_id -> (kind, title)) and `row_of` (doc_id -> index row) may be
    passed in by a caller recommending for many documents, to skip loading them."""
    if row_of is None:
        row_of = {d: i for i, d in enumerate(index.doc_ids)} if index is not None else {}
    text: dict[str, float] = {}
    if doc_id in row_of:
        sims = (index.matrix @ index.matrix[row_of[doc_id]].T).toarray().ravel()
        sims[row_of[doc_id]] = 0.0
        k = min(TEXT_CANDIDATES, len(sims))
        nearest = np.argpartition(-sims, k - 1)[:k] if k < len(sims) else np.arange(len(sims))
        text = {index.doc_ids[r]: float(sims[r]) for r in nearest if sims[r] > 0}
        text.update({index.doc_ids[r]: float(sims[r]) for r in np.flatnonzero(sims >= DUPLICATE_COS)})
    text.pop(doc_id, None)

    seed = _seed_concepts(conn, doc_id)
    seed_total = sum(w for _, w in seed.values()) or 1.0
    shared = _concept_overlap(conn, seed)
    shared.pop(doc_id, None)
    cites = _citations(conn, doc_id)

    duplicates = sorted(((d, c) for d, c in text.items() if c >= DUPLICATE_COS), key=lambda x: -x[1])
    dup_ids = {d for d, _ in duplicates}
    candidates = (set(text) | set(shared) | set(cites)) - dup_ids
    info = docs if docs is not None else _doc_info(conn, candidates | dup_ids)
    meta = dict(((d, (status, rating)) for d, status, rating in
                 conn.execute("SELECT doc_id, read_status, rating FROM user_meta")))
    candidates = {d for d in candidates if d in info and (kind is None or info[d][0] == kind)
                  and (include_read or (meta.get(d, (None, None))[0] or "") != "read")}

    text_max = max((text.get(d, 0.0) for d in candidates), default=0.0) or 1.0
    scored: list[Rec] = []
    for d in candidates:
        concept_ids = sorted(shared.get(d, []), key=lambda c: -seed[c][1])
        concept_share = sum(seed[c][1] for c in concept_ids) / seed_total
        cos = text.get(d, 0.0)
        score = W_TEXT * cos / text_max + W_CONCEPTS * concept_share + W_CITES * (d in cites)
        rating = meta.get(d, (None, None))[1]
        if rating:
            score *= 1 + RATING_STEP * (rating - 3)
        scored.append(Rec(d, info[d][0], info[d][1], score, cos, concept_share, cites.get(d),
                          [seed[c][0] for c in concept_ids]))
    scored.sort(key=lambda r: (-r.score, r.doc_id))
    picked = _mmr(scored[:POOL], index, row_of, top)
    return Recommendations(doc_id, picked, [(d, info.get(d, (None, None))[1], c) for d, c in duplicates],
                           [label for label, _ in seed.values()])


def _mmr(pool: list[Rec], index: Index | None, row_of: dict[str, int], top: int) -> list[Rec]:
    """Maximal marginal relevance: relevance minus the closest pick's text similarity."""
    if not pool:
        return []
    rows = [row_of.get(r.doc_id) for r in pool]
    sim = np.zeros((len(pool), len(pool)))
    have = [i for i, r in enumerate(rows) if r is not None]
    if index is not None and have:
        m = index.matrix[[rows[i] for i in have]]
        gram = (m @ m.T).toarray()
        sim[np.ix_(have, have)] = gram
    rel = np.array([r.score for r in pool])
    rel = rel / (rel.max() or 1.0)
    chosen: list[int] = []
    left = list(range(len(pool)))
    while left and len(chosen) < top:
        if chosen:
            penalty = sim[np.ix_(left, chosen)].max(axis=1)
        else:
            penalty = np.zeros(len(left))
        gains = MMR_LAMBDA * rel[left] - (1 - MMR_LAMBDA) * penalty
        best = left[int(np.argmax(gains))]
        chosen.append(best)
        left.remove(best)
    return [pool[i] for i in chosen]


def _doc_info(conn: sqlite3.Connection, doc_ids: set[str]) -> dict[str, tuple[str, str | None]]:
    ids, out = list(doc_ids), {}
    for i in range(0, len(ids), 900):
        part = ids[i:i + 900]
        for d, k, t in conn.execute(f"SELECT doc_id, kind, title FROM documents WHERE doc_id IN ({','.join('?' * len(part))})",
                                    part):
            out[d] = (k, t)
    return out
