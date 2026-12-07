"""Concept term profiles (docs/architecture.md L2 step 6).

A concept's profile is the centroid of the TF-IDF vectors (the search index's
own rows, `studyapp vectors`) of the articles that carry it as an author
keyword, pruned to its PROFILE_TERMS strongest stems and L2-normalized:
"what an article about this concept is made of". It replaces V2's
Wikipedia-derived topic_token, and is what definitions, Wikipedia matching
and (M3) the chunk tagger compare against.

Stored next to the index as concept_profiles.npz (concepts x index stems) and
concept_ids.json. They are rebuilt when the index or the vocabulary changes.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import scipy.sparse as sp

from studyapp.text import tokenize
from studyapp.use.query import Index

PROFILE_TERMS = 300


@dataclass
class Profiles:
    matrix: sp.csr_matrix          # concepts x stems, rows L2-normalized
    concept_ids: list[int]
    row: dict[int, int]

    def vector(self, concept_id: int) -> sp.csr_matrix | None:
        r = self.row.get(concept_id)
        return None if r is None else self.matrix.getrow(r)

    def as_dict(self, concept_id: int) -> dict[int, float]:
        r = self.row.get(concept_id)
        if r is None:
            return {}
        start, end = self.matrix.indptr[r], self.matrix.indptr[r + 1]
        return dict(zip(self.matrix.indices[start:end].tolist(), self.matrix.data[start:end].tolist()))


def _prune(vec: np.ndarray, k: int = PROFILE_TERMS) -> np.ndarray:
    if np.count_nonzero(vec) > k:
        cut = np.partition(vec, -k)[-k]
        vec = np.where(vec >= cut, vec, 0.0)
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm else vec


def weights(index: Index, text: str, k: int | None = PROFILE_TERMS) -> dict[int, float]:
    """A text weighted like the index ((1 + ln tf) * idf), its k strongest
    stems kept, unit length: {stem column: weight}. Sparse, so it is cheap
    for a sentence as well as a Wikipedia article."""
    w = {}
    for stem, f in tokenize(text).items():
        c = index.col.get(stem)
        if c is not None:
            w[c] = (1 + math.log(f)) * float(index.idf[c])
    if k is not None and len(w) > k:
        w = dict(sorted(w.items(), key=lambda kv: -kv[1])[:k])
    norm = math.sqrt(sum(v * v for v in w.values()))
    return {c: v / norm for c, v in w.items()} if norm else {}


def text_vector(index: Index, text: str, k: int | None = PROFILE_TERMS) -> sp.csr_matrix:
    w = weights(index, text, k)
    cols = np.fromiter(w.keys(), dtype=np.int64, count=len(w))
    vals = np.fromiter(w.values(), dtype=np.float64, count=len(w))
    return sp.csr_matrix((vals, (np.zeros(len(w), dtype=np.int64), cols)), shape=(1, len(index.stems)))


def cosine(a: dict[int, float], b: dict[int, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(c, 0.0) for c, v in a.items())


def build_profiles(conn: sqlite3.Connection, index: Index, exclude: set[str] | None = None) -> Profiles:
    """Profiles of the active article concepts; `exclude`: documents left out
    (the evaluation's hidden articles)."""
    row_of_doc = {d: i for i, d in enumerate(index.doc_ids)}
    members: dict[int, list[int]] = {}
    for cid, doc_id in conn.execute(
        "SELECT DISTINCT k.concept_id, k.doc_id FROM doc_keywords k JOIN concepts c USING (concept_id) "
        "WHERE c.status = 'active' AND c.source = 'article'"
    ):
        if exclude and doc_id in exclude:
            continue
        r = row_of_doc.get(doc_id)
        if r is not None:
            members.setdefault(cid, []).append(r)
    ids = sorted(members)
    rows = []
    for cid in ids:
        centroid = np.asarray(index.matrix[members[cid]].mean(axis=0)).ravel()
        rows.append(sp.csr_matrix(_prune(centroid)))
    matrix = sp.vstack(rows).tocsr() if rows else sp.csr_matrix((0, len(index.stems)))
    return Profiles(matrix, ids, {c: i for i, c in enumerate(ids)})


def save_profiles(profiles: Profiles, directory: Path) -> None:
    sp.save_npz(directory / "concept_profiles.npz", profiles.matrix)
    (directory / "concept_ids.json").write_text(json.dumps(profiles.concept_ids), encoding="utf-8")


def load_profiles(directory: Path) -> Profiles:
    ids = json.loads((directory / "concept_ids.json").read_text(encoding="utf-8"))
    return Profiles(sp.load_npz(directory / "concept_profiles.npz").tocsr(), ids, {c: i for i, c in enumerate(ids)})


def restrict(profiles: Profiles, keep: set[int]) -> Profiles:
    """Only the rows of concepts in `keep` (e.g. the currently active ones)."""
    ids = [c for c in profiles.concept_ids if c in keep]
    rows = [profiles.row[c] for c in ids]
    matrix = profiles.matrix[rows] if rows else sp.csr_matrix((0, profiles.matrix.shape[1]))
    return Profiles(matrix.tocsr(), ids, {c: i for i, c in enumerate(ids)})


def digest(profiles: Profiles) -> str:
    """Content hash of the profiles: changes exactly when a tagger input changes.
    Independent of row order, which the tagger ignores (it looks rows up by
    concept id): the Wikipedia rows once came in file order, then in title
    order, and the same profiles must not look changed."""
    order = sorted(profiles.concept_ids)
    m = profiles.matrix[[profiles.row[c] for c in order]].tocsr() if order else profiles.matrix.tocsr()
    m.sort_indices()
    h = hashlib.sha256(json.dumps(order).encode())
    for part in (m.data, m.indices, m.indptr):
        h.update(np.ascontiguousarray(part).tobytes())
    return h.hexdigest()[:16]


def add_rows(profiles: Profiles, new: dict) -> Profiles:
    """Profiles with extra (or replaced) rows, e.g. Wikipedia concepts."""
    keep = [c for c in profiles.concept_ids if c not in new]
    blocks = [profiles.matrix[[profiles.row[c] for c in keep]]] if keep else []
    blocks += [v if sp.issparse(v) else sp.csr_matrix(v) for v in new.values()]
    ids = keep + list(new)
    matrix = sp.vstack(blocks).tocsr() if blocks else profiles.matrix
    return Profiles(matrix, ids, {c: i for i, c in enumerate(ids)})
