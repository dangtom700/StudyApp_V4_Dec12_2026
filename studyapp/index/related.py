"""Stored recommendation candidates (docs/architecture.md L4; `studyapp related`).

For every document (the seed), every other document is scored on three
library signals:

- text: cosine of the document vectors (the `query` index), divided by the
  seed's best cosine with any document that isn't a near-copy, so it shares
  a range with the others;
- concepts: the IDF weight (concept_stats) of the seed's top SEED_CONCEPTS
  concepts that the other document also has, as a share of the seed's total
  (author keywords first, then its own inferred tags by score x weight;
  inherited tags and tags the owner rejected don't count);
- citation: one cites the other, within the library (DOIs matched lowercase).

score = W_TEXT·text + W_CONCEPTS·concepts + W_CITES·citation. Per seed and
per kind (books, articles), the best MAX_PER_KIND documents scoring at least
MIN_SCORE are stored in doc_related; near-copies (text cosine >=
DUPLICATE_COS) are stored apart (near_copy = 1), never as candidates. A
citation alone (0.15) is below the floor: a pair needs shared text or
concepts too.

Owner data that can change at any moment (ratings, read status) is not in
the stored score: `use/recommend.py` applies it when reading. A rejected tag
changes the seed's concepts themselves, so tag_review rejections are part of
the stage fingerprint instead.

A document's candidates depend on the whole library, so any change to the
inputs (vectors, tags, citations, DOIs, concept weights, rejections)
rebuilds every seed: about 5 min for the library, in blocks of BLOCK seeds
(a dense BLOCK x N block at a time, never a corpus-wide matrix), committing
each block, so a reader always sees one complete list per seed. Documents
get small integer numbers in related_docs (append-only, never reused) to
keep doc_related small.
"""
from __future__ import annotations

import hashlib
import sqlite3
import time
from dataclasses import dataclass

import numpy as np
import scipy.sparse as sp

from studyapp import db
from studyapp.use.query import Index

STAGE = "related"
RELATED_VERSION = 1
MIN_SCORE = 0.25            # stored candidates score at least this ...
MAX_PER_KIND = 30           # ... and at most this many per kind (books, articles) per seed
BLOCK = 500                 # seeds scored at once: a dense BLOCK x N float32 array is ~38 MB at 19k documents
W_TEXT, W_CONCEPTS, W_CITES = 0.5, 0.35, 0.15
SEED_CONCEPTS = 20
DUPLICATE_COS = 0.98
KINDS = ("book", "article")
CITES_IT, CITED_BY = 1, 2   # doc_related.cites bits: the seed cites the other / the other cites the seed


@dataclass
class RelatedResult:
    seeds: int = 0
    rows: int = 0
    skipped: bool = False   # inputs unchanged since the last build
    seconds: float = 0.0


def inputs_digest(conn: sqlite3.Connection) -> str:
    """Everything stored scores depend on, except the index files (whose
    build fingerprint is added by `fingerprint`)."""
    h = hashlib.sha256()
    for query in (
            "SELECT stage, doc_id, text_sha256 FROM stage_state WHERE stage IN ('tags', 'citations') "
            "ORDER BY stage, doc_id",
            "SELECT doc_id, kind, lower(coalesce(doi, '')) FROM documents ORDER BY doc_id",
            "SELECT concept_id, round(weight, 6) FROM concept_stats ORDER BY concept_id",
            "SELECT concept_id FROM concepts WHERE status != 'active' ORDER BY concept_id",
            "SELECT doc_id, concept_id FROM tag_review WHERE verdict = 'reject' ORDER BY doc_id, concept_id"):
        h.update(query.encode())
        for row in conn.execute(query):
            h.update(repr(row).encode())
    return f"{db.get_fingerprint(conn, 'vectors')}:{h.hexdigest()[:16]}"


def fingerprint(conn: sqlite3.Connection, min_score: float = MIN_SCORE, max_per_kind: int = MAX_PER_KIND) -> str:
    """Parameters first, inputs last: `use/recommend.py` compares the last
    part alone to tell whether the stored lists are stale."""
    params = f"v{RELATED_VERSION}/{W_TEXT},{W_CONCEPTS},{W_CITES},{SEED_CONCEPTS},{DUPLICATE_COS}/{min_score}/{max_per_kind}"
    return f"{params}/{inputs_digest(conn)}"


def is_current(conn: sqlite3.Connection) -> bool:
    stored = db.get_fingerprint(conn, STAGE)
    return stored is not None and stored.rsplit("/", 1)[-1] == inputs_digest(conn)


# --- inputs, loaded once ----------------------------------------------------------

def _universe(conn: sqlite3.Connection) -> tuple[list[str], np.ndarray, dict[str, int]]:
    """Every document, ordered by doc_id, with its related_docs number (new
    documents get the next ones; a deleted document's rows go with it)."""
    with conn:
        conn.execute("DELETE FROM related_docs WHERE doc_id NOT IN (SELECT doc_id FROM documents)")
        conn.execute("INSERT OR IGNORE INTO related_docs(doc_id) SELECT doc_id FROM documents ORDER BY doc_id")
        conn.execute("DELETE FROM doc_related WHERE seed NOT IN (SELECT num FROM related_docs) "
                     "OR other NOT IN (SELECT num FROM related_docs)")
    rows = conn.execute("SELECT r.doc_id, r.num FROM related_docs r ORDER BY r.doc_id").fetchall()
    ids = [d for d, _ in rows]
    return ids, np.array([n for _, n in rows], dtype=np.int64), {d: i for i, d in enumerate(ids)}


def _text_matrix(index: Index, pos: dict[str, int]) -> sp.csr_matrix:
    """The index rows in universe order (a document missing from the index
    has an empty row: it can still be related by concepts and citations)."""
    src = [(pos[d], r) for r, d in enumerate(index.doc_ids) if d in pos]
    pick = sp.csr_matrix((np.ones(len(src), dtype=np.float32), ([u for u, _ in src], [r for _, r in src])),
                         shape=(len(pos), len(index.doc_ids)))
    return (pick @ index.matrix.astype(np.float32)).tocsr()


def concept_matrices(conn: sqlite3.Connection, pos: dict[str, int]) -> tuple[sp.csr_matrix, sp.csr_matrix]:
    """S: each document's top concepts with their IDF weights (the seed side);
    B: every concept each document has (the candidate side). Columns are
    concept ids."""
    rejected = set(conn.execute("SELECT doc_id, concept_id FROM tag_review WHERE verdict = 'reject'"))
    s_rows, s_cols, s_vals, kept = [], [], [], {}
    for doc_id, cid, weight in conn.execute(
            "SELECT t.doc_id, t.concept_id, coalesce(s.weight, 1.0) FROM doc_concepts t "
            "JOIN concepts c USING (concept_id) LEFT JOIN concept_stats s USING (concept_id) "
            "WHERE c.status = 'active' AND (t.origin = 'author' OR t.n_chunks > 0) "
            "ORDER BY t.doc_id, t.origin = 'author' DESC, t.score * coalesce(s.weight, 1.0) DESC"):
        if doc_id not in pos or (doc_id, cid) in rejected:
            continue
        seen = kept.setdefault(doc_id, set())
        if cid in seen or len(seen) >= SEED_CONCEPTS:
            continue
        seen.add(cid)
        s_rows.append(pos[doc_id]), s_cols.append(cid), s_vals.append(weight)
    b = {(pos[d], c) for d, c in conn.execute(
        "SELECT doc_id, concept_id FROM doc_concepts WHERE origin = 'author' OR n_chunks > 0")
        if d in pos and (d, c) not in rejected}
    width = 1 + max([0, *s_cols, *(c for _, c in b)])
    s = sp.csr_matrix((np.array(s_vals, dtype=np.float32), (s_rows, s_cols)), shape=(len(pos), width))
    bm = sp.csr_matrix((np.ones(len(b), dtype=np.float32), ([r for r, _ in b], [c for _, c in b])),
                       shape=(len(pos), width))
    return s, bm


def _citation_matrix(conn: sqlite3.Connection, pos: dict[str, int]) -> sp.csr_matrix:
    """C[i, j] = 1 when document i cites document j (both in the library)."""
    pairs = {(pos[a], pos[b]) for a, b in conn.execute(
        "SELECT DISTINCT c.src_doc, d.doc_id FROM citations c JOIN documents d ON lower(d.doi) = c.cited_doi")
        if a in pos and b in pos and a != b}
    return sp.csr_matrix((np.ones(len(pairs), dtype=np.int8), ([a for a, _ in pairs], [b for _, b in pairs])),
                         shape=(len(pos), len(pos)))


# --- the stage --------------------------------------------------------------------

def build_related(conn: sqlite3.Connection, index: Index, *, force: bool = False,
                  min_score: float = MIN_SCORE, max_per_kind: int = MAX_PER_KIND, block: int = BLOCK,
                  progress=None) -> RelatedResult:
    t0 = time.perf_counter()
    fp = fingerprint(conn, min_score, max_per_kind)
    if not force and db.get_fingerprint(conn, STAGE) == fp:
        return RelatedResult(skipped=True, seconds=time.perf_counter() - t0)
    ids, nums, pos = _universe(conn)
    n = len(ids)
    result = RelatedResult(seeds=n)
    if n == 0:
        with conn:
            db.set_fingerprint(conn, STAGE, fp)
        return result
    kind_of = dict(conn.execute("SELECT doc_id, kind FROM documents"))
    kind_masks = {k: np.array([kind_of.get(d) == k for d in ids]) for k in KINDS}
    m = _text_matrix(index, pos)
    mt = m.T.tocsr()
    s, bm = concept_matrices(conn, pos)
    bt = bm.T.tocsr()
    seed_total = np.asarray(s.sum(axis=1)).ravel()
    seed_total[seed_total == 0] = 1.0
    c = _citation_matrix(conn, pos)
    ct = c.T.tocsr()
    k = min(max_per_kind, n)

    for start in range(0, n, block):
        rows = np.arange(start, min(start + block, n))
        width = len(rows)
        cos = (m[rows] @ mt).toarray()
        own = (np.arange(width), rows)
        cos[own] = 0.0
        near = cos >= DUPLICATE_COS
        tmax = np.where(near, 0.0, cos).max(axis=1)
        tmax[tmax == 0] = 1.0
        share = (s[rows] @ bt).toarray() / seed_total[rows, None]
        cites = c[rows].toarray().astype(np.int8) * CITES_IT + ct[rows].toarray().astype(np.int8) * CITED_BY
        score = W_TEXT * cos / tmax[:, None] + W_CONCEPTS * share + W_CITES * (cites > 0)
        valid = ~near & (score >= min_score) & (score > 0)
        valid[own] = False

        out = []
        for kind, mask in kind_masks.items():
            ranked = np.where(valid & mask[None, :], score, -np.inf)
            top = np.argpartition(-ranked, k - 1, axis=1)[:, :k] if k < n else np.tile(np.arange(n), (width, 1))
            for i, j in zip(*np.nonzero(np.isfinite(np.take_along_axis(ranked, top, axis=1)))):
                out.append((i, top[i, j], 0))
        out.extend((i, j, 1) for i, j in zip(*np.nonzero(near)))
        records = [(int(nums[rows[i]]), int(nums[j]), float(score[i, j]), float(cos[i, j]), float(share[i, j]),
                    int(cites[i, j]), flag) for i, j, flag in out]
        seeds = [(int(nums[r]),) for r in rows]
        with conn:
            conn.executemany("DELETE FROM doc_related WHERE seed = ?", seeds)
            conn.executemany("INSERT INTO doc_related(seed, other, score, text_cos, concepts, cites, near_copy) "
                             "VALUES (?,?,?,?,?,?,?)", records)
        result.rows += len(records)
        if progress:
            progress(rows[-1] + 1, n)
    with conn:
        db.set_fingerprint(conn, STAGE, fp)
    result.seconds = time.perf_counter() - t0
    return result
