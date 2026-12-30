"""Stage 2: the documents and chunks that bear on a question.

Documents are ranked by several independent searches, joined by reciprocal
rank fusion (a document's score is the weighted sum of 1 / (RRF_K + rank)):

- vector: TF-IDF cosine with each sub-query (the `query` index);
- abstract: the same cosine over titles and abstracts alone, where a paper says
  what it is about: a paper on fatigue-aware control ranked 1,057th by its whole text;
- fts: BM25 of a document's best chunk naming the sub-query's concept and any of its other words;
- concepts: tags of the concepts the question names;
- feedback: cosine with the question moved towards its own best documents
  (Rocchio), which bridges wording: "component life" finds "degradation";
- neighbours: documents `studyapp related` stored for the best ones so far, and
  the ones they cite, in rounds, until a round brings fewer than NEW_SHARE new
  documents into the pool.

Then each pool document's body chunks are scored against the question and its
best ones kept. Reads only.
"""
from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse as sp

from studyapp.synth.question import Question, SubQuery
from studyapp.text import tokenize
from studyapp.use.passages import _chunk_score, is_reference_text
from studyapp.use.query import Index, prompt_vector

POOL = {"article": 80, "book": 15}      # documents kept per kind
RRF_K = 60
DEPTH = 300                             # ranks each search contributes
FTS_CHUNKS = 2000                       # best chunks read per sub-query
WEIGHTS = {"vector": 1.0, "abstract": 1.0, "fts": 1.0, "concepts": 0.5, "feedback": 1.0, "neighbours": 0.5}
FEEDBACK_DOCS = 10
FEEDBACK_TERMS = 40
FEEDBACK_SHARE = 0.5                    # of the moved vector that comes from the documents
SEEDS = 20                              # documents whose neighbours are looked up per round
MAX_ROUNDS = 3
NEW_SHARE = 0.05
CHUNKS_PER_DOC = 3


@dataclass
class DocHit:
    doc_id: str
    kind: str
    score: float
    found_by: list[str]                 # the searches that ranked it


@dataclass
class ChunkHit:
    chunk_id: int
    doc_id: str
    seq: int
    start: int                          # offsets into doc_text.text
    end: int
    score: float


@dataclass
class Evidence:
    docs: list[DocHit]                  # best first
    chunks: list[ChunkHit]
    q: np.ndarray                       # the question's vector over the index's stems, feedback included
    # The same without the subject's own words: "model predictive control" shares its stems
    # with "life prediction model", so sentences are scored on this and on naming the subject.
    # (Demoting documents that never name it was tried: recall at 80 fell, 0.41 -> 0.34.)
    asked: np.ndarray
    subject: re.Pattern | None = None   # any name of the subject
    rounds: list[int] = field(default_factory=list)     # new pool documents per neighbour round


def _top(scores: np.ndarray, doc_ids: list[str], n: int = DEPTH) -> list[str]:
    n = min(n, len(scores))
    if not n:
        return []
    best = np.argpartition(-scores, n - 1)[:n]
    best = best[np.argsort(-scores[best], kind="stable")]
    return [doc_ids[i] for i in best if scores[i] > 0]


class Abstracts:
    """TF-IDF over the articles' titles and abstracts, built in memory (~6 s for 16k)."""

    def __init__(self, conn: sqlite3.Connection):
        self.doc_ids: list[str] = []
        texts = []
        for d, title, abstract in conn.execute(
                "SELECT d.doc_id, d.title, m.abstract FROM documents d JOIN article_meta m USING (doc_id) "
                "WHERE d.kind = 'article' AND d.text_status = 'ok' ORDER BY d.doc_id"):
            self.doc_ids.append(d)
            texts.append(tokenize(f"{title or ''}\n{abstract or ''}"))
        df = Counter(s for t in texts for s in t)
        self.col = {s: i for i, s in enumerate(df)}
        self.idf = np.array([math.log((len(texts) + 1) / (n + 1)) + 1 for n in df.values()], dtype=np.float32)
        indptr, indices, data = [0], [], []
        for t in texts:
            w = [(1 + math.log(n)) * float(self.idf[self.col[s]]) for s, n in t.items()]
            norm = math.sqrt(sum(x * x for x in w)) or 1.0
            indices += [self.col[s] for s in t]
            data += [x / norm for x in w]
            indptr.append(len(indices))
        self.matrix = sp.csr_matrix((np.array(data, np.float32), indices, indptr), shape=(len(texts), len(df)))

    def rank(self, text: str) -> list[str]:
        q = np.zeros(len(self.col), dtype=np.float32)
        for s, n in tokenize(text).items():
            if s in self.col:
                q[self.col[s]] = (1 + math.log(n)) * self.idf[self.col[s]]
        return _top(self.matrix @ q, self.doc_ids)


def _any(terms: list[str]) -> str:
    clean = [" ".join(re.findall(r"[^\W_]+", t)) for t in terms]
    return " OR ".join(f'"{t}"' for t in dict.fromkeys(clean) if t)


def _fts(conn: sqlite3.Connection, sub: SubQuery) -> list[str]:
    """Documents by their best passage naming the concept and any of the other
    words; with only one of the two, by that alone."""
    subject, rest = _any(sub.subject), _any(sub.rest)
    query = f"({subject}) AND ({rest})" if subject and rest else subject or rest or _any(sub.text.split())
    if not query:
        return []
    out: dict[str, None] = {}
    for (doc_id,) in conn.execute(
            "SELECT c.doc_id FROM (SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?) f "
            "JOIN chunks c ON c.chunk_id = f.rowid", (query, FTS_CHUNKS)):
        out.setdefault(doc_id)
        if len(out) >= DEPTH:
            break
    return list(out)


def _concepts(conn: sqlite3.Connection, concept_ids: list[int]) -> list[str]:
    """Documents by the weight of the question's concepts they are tagged with."""
    if not concept_ids:
        return []
    marks = ",".join("?" * len(concept_ids))
    return [d for (d,) in conn.execute(
        f"SELECT doc_id FROM (SELECT t.doc_id, t.concept_id, max(CASE WHEN t.origin = 'author' THEN 1.5 ELSE min(t.score, 1.5) END)"
        f"  * coalesce(max(s.weight), 1.0) w FROM doc_concepts t LEFT JOIN concept_stats s USING (concept_id) "
        f"  WHERE t.concept_id IN ({marks}) AND NOT EXISTS (SELECT 1 FROM tag_review r WHERE r.doc_id = t.doc_id "
        f"  AND r.concept_id = t.concept_id AND r.verdict = 'reject') GROUP BY t.doc_id, t.concept_id) "
        f"GROUP BY doc_id ORDER BY sum(w) DESC, doc_id LIMIT ?", (*concept_ids, DEPTH))]


def feedback_vector(index: Index, q: np.ndarray, doc_rows: list[int]) -> np.ndarray:
    """q moved towards the heaviest shared terms of the documents in `doc_rows`."""
    if not doc_rows:
        return q
    mean = np.asarray(index.matrix[doc_rows].mean(axis=0)).ravel()
    spread = np.diff(index.matrix[doc_rows].tocsc().indptr)
    mean[spread < min(3, len(doc_rows))] = 0        # one paper's own words are not the topic's
    if np.count_nonzero(mean) > FEEDBACK_TERMS:
        mean[mean < np.partition(mean, -FEEDBACK_TERMS)[-FEEDBACK_TERMS]] = 0
    norm = float(np.linalg.norm(mean))
    if not norm:
        return q
    out = (1 - FEEDBACK_SHARE) * q + FEEDBACK_SHARE * mean / norm
    return (out / np.linalg.norm(out)).astype(np.float32)


def _neighbours(conn: sqlite3.Connection, seeds: list[str]) -> list[str]:
    """Documents near the seeds: stored similarity, plus a citation from a seed."""
    marks = ",".join("?" * len(seeds))
    score: dict[str, float] = {}
    for d, s in conn.execute(
            f"SELECT o.doc_id, sum(r.score) FROM doc_related r JOIN related_docs n ON n.num = r.seed "
            f"JOIN related_docs o ON o.num = r.other WHERE n.doc_id IN ({marks}) AND r.near_copy = 0 GROUP BY o.doc_id",
            seeds):
        score[d] = s
    for d, n in conn.execute(
            f"SELECT d.doc_id, count(*) FROM citations c JOIN documents d ON lower(d.doi) = c.cited_doi "
            f"WHERE c.src_doc IN ({marks}) GROUP BY d.doc_id", seeds):
        score[d] = score.get(d, 0.0) + 0.5 * n
    return sorted(score, key=lambda d: (-score[d], d))[:DEPTH]


def subject_pattern(question: Question) -> re.Pattern | None:
    names = question.subqueries[0].subject if question.subqueries else []
    if not names:
        return None
    any_name = "|".join(r"[\s-]+".join(map(re.escape, n.split())) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"\b(?:{any_name})s?\b", re.I)


def fuse(rankings: list[tuple[str, list[str]]], weights: dict[str, float] = WEIGHTS) -> tuple[dict[str, float], dict[str, list[str]]]:
    """Reciprocal rank fusion. A search run for several sub-queries shares its
    weight among them, so more sub-queries don't outvote the other searches."""
    runs: dict[str, int] = {}
    for name, _ in rankings:
        runs[name] = runs.get(name, 0) + 1
    score: dict[str, float] = {}
    found: dict[str, list[str]] = {}
    for name, docs in rankings:
        for rank, d in enumerate(docs, 1):
            score[d] = score.get(d, 0.0) + weights[name] / runs[name] / (RRF_K + rank)
            if name not in found.setdefault(d, []):
                found[d].append(name)
    return score, found


def _pool(score: dict[str, float], kinds: dict[str, str], pool: dict[str, int], blocked: set[str]) -> list[str]:
    left, out = dict(pool), []
    for d in sorted(score, key=lambda d: (-score[d], d)):
        kind = kinds.get(d)
        if kind and left.get(kind, 0) > 0 and d not in blocked:
            left[kind] -= 1
            out.append(d)
    return out


def retrieve(conn: sqlite3.Connection, index: Index, question: Question, *, abstracts: Abstracts | None = None,
             pool: dict[str, int] = POOL,
             weights: dict[str, float] = WEIGHTS, chunks: bool = True) -> Evidence:
    abstracts = abstracts or Abstracts(conn)
    kinds: dict[str, str] = {}
    copies: dict[str, str] = {}         # lower(doi) -> the copy kept (a paper held twice is one paper)
    second: set[str] = set()
    for d, kind, doi in conn.execute("SELECT doc_id, kind, lower(doi) FROM documents WHERE text_status = 'ok' ORDER BY doc_id"):
        kinds[d] = kind
        if doi and copies.setdefault(doi, d) != d:
            second.add(d)
    row = {d: i for i, d in enumerate(index.doc_ids)}
    pattern = subject_pattern(question)

    rankings: list[tuple[str, list[str]]] = []
    q0 = prompt_vector(index, question.subqueries[0].text)[0] if question.subqueries else np.zeros(len(index.stems), np.float32)
    for sub in question.subqueries:
        rankings.append(("vector", _top(index.matrix @ prompt_vector(index, sub.text)[0], index.doc_ids)))
        rankings.append(("fts", _fts(conn, sub)))
        rankings.append(("abstract", abstracts.rank(sub.text)))
    rankings.append(("concepts", _concepts(conn, [c for c, _ in question.concepts])))
    score, _ = fuse(rankings, weights)
    best = [d for d in _pool(score, kinds, {"article": FEEDBACK_DOCS}, second) if d in row]
    q = feedback_vector(index, q0, [row[d] for d in best])
    rankings.append(("feedback", _top(index.matrix @ q, index.doc_ids)))

    score, found = fuse(rankings, weights)
    chosen = _pool(score, kinds, pool, second)
    rounds: list[int] = []
    while chosen and weights.get("neighbours") and len(rounds) < MAX_ROUNDS:
        near = ("neighbours", _neighbours(conn, chosen[:SEEDS]))
        score, found = fuse(rankings + [near], weights)         # the latest seeds' neighbours replace the last round's
        now = _pool(score, kinds, pool, second)
        rounds.append(len(set(now) - set(chosen)))
        chosen = now
        if rounds[-1] < NEW_SHARE * len(chosen):
            break
    docs = [DocHit(d, kinds[d], score[d], found[d]) for d in chosen]
    asked = q.copy()
    first = question.subqueries[0] if question.subqueries else None
    if first and first.rest:
        for name in first.subject:
            for stem in tokenize(name):
                if stem in index.col:
                    asked[index.col[stem]] = 0
        for stem in tokenize(" ".join(first.rest)):         # a word both in the subject and asked about: kept
            if stem in index.col:
                asked[index.col[stem]] = q[index.col[stem]]
    if not asked.any():
        asked = q
    return Evidence(docs, best_chunks(conn, index, q, chosen) if chunks else [], q, asked, pattern, rounds)


def best_chunks(conn: sqlite3.Connection, index: Index, q: np.ndarray, doc_ids: list[str],
                per_doc: int = CHUNKS_PER_DOC) -> list[ChunkHit]:
    """Each document's body chunks closest to q."""
    weights = {int(c): float(q[c]) for c in np.flatnonzero(q)}
    out: list[ChunkHit] = []
    for d in doc_ids:
        (text,) = conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (d,)).fetchone()
        scored = []
        for chunk_id, seq, a, b in conn.execute(
                "SELECT chunk_id, seq, char_start, char_end FROM chunks WHERE doc_id = ? ORDER BY seq", (d,)):
            body = text[a:b]
            if not is_reference_text(body):
                s = _chunk_score(body, index, weights)
                if s > 0 and not math.isnan(s):
                    scored.append(ChunkHit(chunk_id, d, seq, a, b, s))
        out += sorted(scored, key=lambda c: (-c.score, c.seq))[:per_doc]
    return out
