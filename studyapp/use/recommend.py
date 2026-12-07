"""Recommendations from a document you have (docs/architecture.md L4; `studyapp recommend`).

Reads the candidates `studyapp related` stored (index/related.py: text,
concept and citation signals blended, at most MAX_PER_KIND per kind scoring
at least MIN_SCORE) and nothing else: no index is loaded and nothing is
scored live, so a query takes milliseconds. A document without stored
candidates (added since the last `related`) raises NoRecommendations.

When reading:
1. the kind filter, and documents marked read are skipped (user_meta);
2. ratings: the stored score times (1 + RATING_STEP·(rating - 3));
3. MMR re-ranking over the candidates, so ten near-identical handbooks
   don't fill the list. The similarity between two candidates is their
   stored text cosine (either direction); a pair that isn't stored fell
   below both documents' lists and counts as 0;
4. each result says why: shared concepts (worked out for the results only),
   the citation, the text similarity.

Near-copies (text cosine >= DUPLICATE_COS) are listed apart, as possible
duplicates, never recommended. `stale` tells the caller that the library
changed since the lists were built.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

import numpy as np

from studyapp import db
from studyapp.index.related import CITED_BY, CITES_IT, SEED_CONCEPTS, STAGE, is_current

RATING_STEP = 0.1
MMR_LAMBDA = 0.7
CITATION_TEXT = {CITES_IT: "the seed cites it", CITED_BY: "it cites the seed",
                 CITES_IT | CITED_BY: "they cite each other"}


class NoRecommendations(RuntimeError):
    pass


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
    stale: bool = False       # the library changed since `studyapp related` last ran


def _seed_concepts(conn: sqlite3.Connection, doc_id: str) -> dict[int, tuple[str, float]]:
    """The seed's top concepts with their IDF weights: author keywords first,
    then its own inferred tags by score x weight (not inherited ones). The
    same choice index/related.py makes in bulk."""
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


def _shared(conn: sqlite3.Connection, seed: dict[int, tuple[str, float]], doc_ids: list[str]) -> dict[str, list[str]]:
    """The seed's concepts each document also has, heaviest first."""
    if not seed or not doc_ids:
        return {}
    cids = list(seed)
    found: dict[str, set[int]] = {}
    for d, cid in conn.execute(
            f"SELECT t.doc_id, t.concept_id FROM doc_concepts t WHERE t.doc_id IN ({','.join('?' * len(doc_ids))}) "
            f"AND t.concept_id IN ({','.join('?' * len(cids))}) AND (t.origin = 'author' OR t.n_chunks > 0) "
            "AND NOT EXISTS (SELECT 1 FROM tag_review r WHERE r.doc_id = t.doc_id AND r.concept_id = t.concept_id "
            "                AND r.verdict = 'reject')", [*doc_ids, *cids]):
        found.setdefault(d, set()).add(cid)
    return {d: [seed[c][0] for c in sorted(cs, key=lambda c: (-seed[c][1], c))] for d, cs in found.items()}


def recommend(conn: sqlite3.Connection, doc_id: str, *, top: int = 10, kind: str | None = None,
              include_read: bool = False, check_stale: bool = True) -> Recommendations:
    """`check_stale=False` skips the staleness check (a digest of the library's
    stage state, ~0.1 s), for callers recommending for many documents."""
    row = conn.execute("SELECT num FROM related_docs WHERE doc_id = ?", (doc_id,)).fetchone()
    built = db.get_fingerprint(conn, STAGE) is not None
    if row is None or (not built and not conn.execute("SELECT 1 FROM doc_related WHERE seed = ? LIMIT 1",
                                                     (row[0],)).fetchone()):
        raise NoRecommendations("no stored recommendations for this document: run `studyapp related`")
    rows = conn.execute(
        "SELECT r.other, d.doc_id, d.kind, d.title, r.score, r.text_cos, r.concepts, r.cites, r.near_copy, "
        "       u.read_status, u.rating "
        "FROM doc_related r JOIN related_docs n ON n.num = r.other JOIN documents d ON d.doc_id = n.doc_id "
        "LEFT JOIN user_meta u ON u.doc_id = d.doc_id WHERE r.seed = ?", (row[0],)).fetchall()

    duplicates = sorted(((d, t, cos) for _, d, _, t, _, cos, _, _, near, _, _ in rows if near), key=lambda x: -x[2])
    pool: list[tuple[int, Rec]] = []
    for num, d, k, title, score, cos, share, cites, near, status, rating in rows:
        if near or (kind and k != kind) or (not include_read and (status or "") == "read"):
            continue
        if rating:
            score *= 1 + RATING_STEP * (rating - 3)
        pool.append((num, Rec(d, k, title, score, cos, share, CITATION_TEXT.get(cites))))
    pool.sort(key=lambda x: (-x[1].score, x[1].doc_id))

    picked = _mmr(conn, pool, top)
    seed = _seed_concepts(conn, doc_id)
    shared = _shared(conn, seed, [r.doc_id for r in picked])
    for r in picked:
        r.shared = shared.get(r.doc_id, [])
    return Recommendations(doc_id, picked, duplicates, [label for label, _ in seed.values()],
                           stale=check_stale and not is_current(conn))


def _mmr(conn: sqlite3.Connection, pool: list[tuple[int, Rec]], top: int) -> list[Rec]:
    """Maximal marginal relevance: relevance minus the closest pick's text
    similarity, both from doc_related."""
    if not pool:
        return []
    at = {num: i for i, (num, _) in enumerate(pool)}
    sim = np.zeros((len(pool), len(pool)))
    nums = list(at)
    marks = ",".join("?" * len(nums))
    for a, b, cos in conn.execute(f"SELECT seed, other, text_cos FROM doc_related "
                                  f"WHERE seed IN ({marks}) AND other IN ({marks})", nums + nums):
        i, j = at[a], at[b]
        sim[i, j] = sim[j, i] = max(sim[i, j], cos)
    rel = np.array([r.score for _, r in pool])
    rel = rel / (rel.max() or 1.0)
    chosen: list[int] = []
    left = list(range(len(pool)))
    while left and len(chosen) < top:
        penalty = sim[np.ix_(left, chosen)].max(axis=1) if chosen else np.zeros(len(left))
        best = left[int(np.argmax(MMR_LAMBDA * rel[left] - (1 - MMR_LAMBDA) * penalty))]
        chosen.append(best)
        left.remove(best)
    return [pool[i][1] for i in chosen]
