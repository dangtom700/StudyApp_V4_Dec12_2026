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


BUILDING = ".building"     # present while `studyapp vectors` replaces the index files


class IndexIncomplete(RuntimeError):
    pass


def check_index_files(directory: Path) -> None:
    """Refuse an index whose files are not from one build: an interrupted
    rebuild leaves new stems or doc ids next to the old matrix, and every
    score would go to the wrong document."""
    if (directory / BUILDING).exists():
        raise IndexIncomplete(f"the last index build in {directory} was interrupted: run `studyapp vectors --force`")


@dataclass
class Index:
    matrix: sp.csr_matrix      # docs x stems, rows L2-normalized
    idf: np.ndarray
    stems: list[str]
    col: dict[str, int]
    doc_ids: list[str]


def load_index(directory: Path) -> Index:
    check_index_files(directory)
    stems = json.loads((directory / "stems.json").read_text(encoding="utf-8"))
    index = Index(
        matrix=sp.load_npz(directory / "doc_tfidf.npz").tocsr(),
        idf=np.load(directory / "idf.npy"),
        stems=stems,
        col={s: i for i, s in enumerate(stems)},
        doc_ids=json.loads((directory / "doc_ids.json").read_text(encoding="utf-8")),
    )
    if index.matrix.shape != (len(index.doc_ids), len(stems)) or len(index.idf) != len(stems):
        raise IndexIncomplete(f"the index files in {directory} don't match (matrix {index.matrix.shape}, "
                              f"{len(index.doc_ids):,} doc ids, {len(stems):,} stems): run `studyapp vectors --force`")
    return index


@dataclass
class Hit:
    rank: int
    score: float
    kind: str
    title: str | None
    doc_id: str
    terms: list[str] = field(default_factory=list)   # stems contributing most
    journal: str | None = None
    year: int | None = None
    cited_by: int = 0                                 # library documents citing it
    passage: object = None                            # passages.Passage, for the top hits


@dataclass
class QueryResult:
    hits: list[Hit]
    n_terms: int                 # distinct prompt stems
    ignored: list[str]           # prompt stems not in the index vocabulary
    n_matching: int              # documents with a score above 0


def read_prompt(path: Path) -> str:
    """The prompt's content (use/prompts.parse_prompt): `#` comment lines and a
    header's bookkeeping (Repo, Period, ...) dropped, Topic/Goal/Anchor kept,
    URLs, paths and dates removed."""
    from studyapp.use.prompts import read_spec
    return read_spec(path).text.strip()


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
    *,
    year_from: int | None = None,
    year_to: int | None = None,
    journal: str | None = None,
    passages: int = 20,
) -> QueryResult:
    """Year and journal filters apply to article metadata (`studyapp enrich`):
    documents without it (books) drop out when either is given. Passages are
    located for the first `passages` hits."""
    from studyapp.corpus.citations import cited_by_counts
    from studyapp.use.passages import best_passage

    q, n_terms, ignored = prompt_vector(index, text)
    scores = index.matrix @ q

    meta = {
        doc_id: (k, title, jn or code, year, f"{jn or ''} {code or ''}".lower())
        for doc_id, k, title, jn, code, year in conn.execute(
            "SELECT d.doc_id, d.kind, d.title, m.journal, m.journal_code, m.year "
            "FROM documents d LEFT JOIN article_meta m USING (doc_id)")
    }
    missing = ("?", None, None, None, "")
    rows = np.flatnonzero(scores > 0)

    def keep(r: int) -> bool:
        k, _, _, year, journal_text = meta.get(index.doc_ids[r], missing)
        if kind and k != kind:
            return False
        if (year_from or year_to) and (year is None or (year_from and year < year_from)
                                       or (year_to and year > year_to)):
            return False
        return not journal or journal.lower() in journal_text

    if kind or year_from or year_to or journal:
        rows = np.array([r for r in rows if keep(r)], dtype=np.int64)
    n_matching = len(rows)
    rows = rows[np.argsort(-scores[rows], kind="stable")]
    if top is not None:
        rows = rows[:top]

    hits = []
    for rank_no, r in enumerate(rows, 1):
        doc_id = index.doc_ids[r]
        k, title, jn, year, _ = meta.get(doc_id, missing)
        row = index.matrix.getrow(r)
        contrib = row.data * q[row.indices]
        best = row.indices[np.argsort(-contrib)[:explain_terms]]
        hits.append(Hit(rank_no, float(scores[r]), k, title, doc_id, [index.stems[c] for c in best],
                        journal=jn, year=year))
    counts = cited_by_counts(conn, [h.doc_id for h in hits])
    for h in hits:
        h.cited_by = counts.get(h.doc_id, 0)
        if h.rank <= passages:
            h.passage = best_passage(conn, index, q, h.doc_id)
    return QueryResult(hits, n_terms, ignored, n_matching)


def unindexed_count(conn: sqlite3.Connection, index: Index) -> int:
    """Usable documents the index does not cover (ingested after the last
    `studyapp vectors`)."""
    indexed = set(index.doc_ids)
    return sum(1 for (d,) in conn.execute("SELECT doc_id FROM documents WHERE text_status = 'ok'") if d not in indexed)
