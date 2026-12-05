"""Rank books and articles against a free-text prompt (the V2/V3 "query from
prompt" step).

The prompt is tokenized exactly like the documents, weighted the same way
(sublinear TF-IDF over the index vocabulary, L2-normalized), and scored by
cosine against every document vector: one sparse matrix-vector product.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import scipy.sparse as sp

from studyapp.text import tokenize


@dataclass
class Index:
    matrix: sp.csr_matrix      # docs x stems, rows L2-normalized
    idf: np.ndarray
    stems: list[str]
    col: dict[str, int]
    doc_ids: list[str]


def load_index(directory: Path) -> Index:
    stems = json.loads((directory / "stems.json").read_text(encoding="utf-8"))
    return Index(
        matrix=sp.load_npz(directory / "doc_tfidf.npz").tocsr(),
        idf=np.load(directory / "idf.npy"),
        stems=stems,
        col={s: i for i, s in enumerate(stems)},
        doc_ids=json.loads((directory / "doc_ids.json").read_text(encoding="utf-8")),
    )


@dataclass
class Hit:
    rank: int
    score: float
    kind: str
    title: str | None
    doc_id: str
    terms: list[str] = field(default_factory=list)   # stems contributing most


@dataclass
class QueryResult:
    hits: list[Hit]
    n_terms: int                 # distinct prompt stems
    ignored: list[str]           # prompt stems not in the index vocabulary
    n_matching: int              # documents with a score above 0


def read_prompt(path: Path) -> str:
    """The prompt file's text without blank or `#` comment lines."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#")).strip()


def prompt_vector(index: Index, text: str) -> tuple[np.ndarray, int, list[str]]:
    freq = tokenize(text)
    q = np.zeros(len(index.stems), dtype=np.float32)
    ignored = []
    for stem, f in freq.items():
        c = index.col.get(stem)
        if c is None:
            ignored.append(stem)
        else:
            q[c] = (1 + math.log(f)) * index.idf[c]
    norm = float(np.linalg.norm(q))
    return (q / norm if norm else q), len(freq), sorted(ignored)


def rank(
    index: Index,
    conn: sqlite3.Connection,
    text: str,
    top: int | None = 20,
    kind: str | None = None,
    explain_terms: int = 3,
) -> QueryResult:
    q, n_terms, ignored = prompt_vector(index, text)
    scores = index.matrix @ q

    meta = {doc_id: (k, title) for doc_id, k, title in conn.execute("SELECT doc_id, kind, title FROM documents")}
    rows = np.flatnonzero(scores > 0)
    if kind:
        rows = np.array([r for r in rows if meta.get(index.doc_ids[r], ("",))[0] == kind], dtype=np.int64)
    n_matching = len(rows)
    rows = rows[np.argsort(-scores[rows], kind="stable")]
    if top is not None:
        rows = rows[:top]

    hits = []
    for rank_no, r in enumerate(rows, 1):
        doc_id = index.doc_ids[r]
        k, title = meta.get(doc_id, ("?", None))
        row = index.matrix.getrow(r)
        contrib = row.data * q[row.indices]
        best = row.indices[np.argsort(-contrib)[:explain_terms]]
        hits.append(Hit(rank_no, float(scores[r]), k, title, doc_id, [index.stems[c] for c in best]))
    return QueryResult(hits, n_terms, ignored, n_matching)


def unindexed_count(conn: sqlite3.Connection, index: Index) -> int:
    """Usable documents the index does not cover (ingested after the last
    `studyapp vectors`)."""
    indexed = set(index.doc_ids)
    return sum(1 for (d,) in conn.execute("SELECT doc_id FROM documents WHERE text_status = 'ok'") if d not in indexed)
