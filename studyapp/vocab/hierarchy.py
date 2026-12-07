"""Relations between concepts (docs/architecture.md L2 step 5).

broader:  a label that ends with another concept's label, word for word, is
          narrower than it: "nonlinear model predictive control" -> "model
          predictive control"; "proton exchange membrane fuel cell" -> "fuel
          cell". Only the closest (longest) such parent is recorded; the rest
          of the chain follows from it.
related:  concepts that are author keywords of the same articles more often
          than chance: pointwise mutual information over article keyword
          sets, with at least RELATED_MIN_COUNT shared articles; the top
          RELATED_TOP per concept.

Both are computed over active concepts only. A relation is (src, dst, rel):
for 'broader', dst is the broader concept.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from itertools import combinations

RELATED_MIN_COUNT = 3
RELATED_TOP = 10


def broader_pairs(labels: dict[int, list[str]]) -> list[tuple[int, int]]:
    """labels: concept -> word labels (no acronyms). Returns (narrower, broader)."""
    owner = {}
    for cid, ls in labels.items():
        for label in ls:
            owner.setdefault(label, cid)
    pairs = set()
    for cid, ls in labels.items():
        best = None                                   # (n words, parent)
        for label in ls:
            words = label.split()
            for start in range(1, len(words)):
                parent = owner.get(" ".join(words[start:]))
                if parent is not None and parent != cid:
                    if best is None or len(words) - start > best[0]:
                        best = (len(words) - start, parent)
                    break                             # longest suffix of this label found
        if best:
            pairs.add((cid, best[1]))
    # A 2-cycle (each a suffix of the other through different labels) is noise.
    return sorted(p for p in pairs if (p[1], p[0]) not in pairs)


def related_pairs(doc_concepts: dict[str, set[int]], min_count: int = RELATED_MIN_COUNT,
                  top: int = RELATED_TOP) -> list[tuple[int, int, float]]:
    """(src, dst, pmi): each concept's top co-keyword concepts."""
    n_docs = len(doc_concepts)
    single: Counter = Counter()
    joint: Counter = Counter()
    for concepts in doc_concepts.values():
        single.update(concepts)
        joint.update(combinations(sorted(concepts), 2))
    best: dict[int, list[tuple[float, int]]] = defaultdict(list)
    for (a, b), n_ab in joint.items():
        if n_ab < min_count:
            continue
        pmi = math.log(n_ab * n_docs / (single[a] * single[b]))
        if pmi > 0:
            best[a].append((pmi, b))
            best[b].append((pmi, a))
    out = []
    for a, cands in best.items():
        for pmi, b in sorted(cands, reverse=True)[:top]:
            out.append((a, b, round(pmi, 4)))
    return out
