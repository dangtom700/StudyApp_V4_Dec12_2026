"""Chunk tags -> document tags (docs/architecture.md L3 rollup).

score = top_mean x (1 + ln(1 + coverage)), where

- top_mean is the mean of the top `share` (10%) of the document's chunk
  scores for the concept, at least one chunk's worth, chunks without the
  concept counting 0;
- coverage is the share of the document's chunks tagged with it.

Both are fractions of the document, so length doesn't inflate a score (V3's
own review measured length bias, Spearman +0.42): a book stored twice over
has the same chunk-score distribution, hence exactly the same scores. A
literal "mean of the top 3 chunks" wouldn't be: [a, b, c] becomes [a, a, b].

A broader concept inherits gamma x its narrower concept's score when that is
higher than its own (up to three levels: fuel cell <- PEM fuel cell <- ...).
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class DocTag:
    concept_id: int
    score: float
    coverage: float | None   # share of the document's chunks tagged with it; None: inherited only
    n_chunks: int
    first_chunk: int | None  # seq of the first tagged chunk: where it starts
    first_page: int | None
    inherited_from: int | None = None


def top_mean(scores: list[float], n_chunks: int, share: float) -> float:
    """Mean of the top `share` of n_chunks scores (absent chunks are 0), with
    fractional weight at the edge so the result depends only on the score
    distribution, never on the number of chunks."""
    mass = max(1.0, share * n_chunks)
    left, total = mass, 0.0
    for v in sorted(scores, reverse=True):
        take = min(1.0, left)
        total += take * v
        left -= take
        if left <= 0:
            break
    return total / mass


def rollup(per_chunk: list[list[tuple[int, float]]], positions: list[tuple[int, int | None]],
           broader: dict[int, list[int]], share: float = 0.1, gamma: float = 0.5) -> list[DocTag]:
    """per_chunk[i]: (concept, score) tags of chunk i, at positions[i] = (seq, page)."""
    n = len(per_chunk)
    if not n:
        return []
    scores: dict[int, list[float]] = {}
    first: dict[int, tuple[int, int | None]] = {}
    for tags, pos in zip(per_chunk, positions):
        for cid, s in tags:
            scores.setdefault(cid, []).append(s)
            if cid not in first or pos[0] < first[cid][0]:
                first[cid] = pos
    out: dict[int, DocTag] = {}
    for cid, ss in scores.items():
        coverage = len(ss) / n
        out[cid] = DocTag(cid, top_mean(ss, n, share) * (1 + math.log1p(coverage)), coverage, len(ss),
                          first[cid][0], first[cid][1])
    if gamma > 0:
        for _ in range(3):
            changed = False
            for child in list(out):
                t = out[child]
                for parent in broader.get(child, ()):
                    inherited = gamma * t.score
                    own = out.get(parent)
                    if own is None:
                        out[parent] = replace(t, concept_id=parent, score=inherited, coverage=None, n_chunks=0,
                                              inherited_from=child)   # no chunk of its own
                        changed = True
                    elif inherited > own.score + 1e-12:
                        out[parent] = replace(own, score=inherited, inherited_from=child)
                        changed = True
            if not changed:
                break
    return sorted(out.values(), key=lambda t: (-t.score, t.concept_id))


# --- ranking prior ---------------------------------------------------------------
# A concept in the top 10 of half the library says little about any one document
# ("control", "optimization"): documents rank their tags by score x weight, with
# weight = ln(1 + N / (df + 1)) ** IDF_POWER, df = documents having it in their top
# DF_TOP. Measured on the article hold-out: P@5 0.240 -> 0.250, R@10 0.660 -> 0.678.
# Stored scores stay raw (explainable from their two signals); only the order uses it.
IDF_POWER = 0.5
DF_TOP = 10


def concept_weights(top_lists, power: float = IDF_POWER) -> dict[int, tuple[int, float]]:
    """{concept: (df, weight)} from each document's ranked concept ids."""
    df: dict[int, int] = {}
    n = 0
    for ids in top_lists:
        n += 1
        for cid in set(ids[:DF_TOP]):
            df[cid] = df.get(cid, 0) + 1
    return {c: (d, math.log(1 + n / (d + 1)) ** power) for c, d in df.items()}


def ranked(tags: list[DocTag], weights: dict[int, tuple[int, float]]) -> list[DocTag]:
    """Tags in display order: score x the concept's weight (1 for an unseen concept)."""
    return sorted(tags, key=lambda t: (-t.score * weights.get(t.concept_id, (0, 1.0))[1], t.concept_id))


def broader_map(conn: sqlite3.Connection) -> dict[int, list[int]]:
    """narrower concept -> its broader concepts."""
    out: dict[int, list[int]] = {}
    for src, dst in conn.execute("SELECT src, dst FROM concept_relations WHERE rel = 'broader' ORDER BY src, dst"):
        out.setdefault(src, []).append(dst)
    return out
