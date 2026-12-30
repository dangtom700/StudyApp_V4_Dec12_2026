"""Stage 4: claims -> themes, and which of a theme's quotes to show.

Claims are clustered by their words and the concepts they name (TF-IDF, the
question's own words damped, since every claim holds them; reduced by SVD;
Ward linkage). A theme is named by the concepts that set it apart (class-based
TF-IDF). Its quotes are picked by LexRank salience times the claim's own
score, by maximal marginal relevance so that ten papers saying the same thing
don't fill the theme, and at most PER_DOC from one document.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage

from studyapp.index.tagger import Lexicon
from studyapp.synth.claims import Claim
from studyapp.text import stop_words, tokenize
from studyapp.use.query import Index

CLAIMS_PER_THEME = 25
MIN_THEMES, MAX_THEMES = 3, 8
MIN_CLAIMS = 3              # a smaller cluster goes to "Other findings"
SHOWN = 6
PER_DOC = 2
MMR_LAMBDA = 0.7
ASKED_WEIGHT = 0.3          # of the question's own words, when clustering
CONCEPT_WEIGHT = 1.5        # of a named concept, against one average word
DIMENSIONS = 40
LEXRANK_COS, LEXRANK_DAMPING = 0.1, 0.15
OTHER = "Other findings"
_WORD_RE = re.compile(r"[A-Za-z][a-z]{3,}")


@dataclass
class Theme:
    label: str
    claims: list[Claim]         # best first
    shown: list[Claim]


def vectors(claims: list[Claim], index: Index, *, asked: np.ndarray | None = None, lexicon: Lexicon | None = None) -> np.ndarray:
    """claims x terms, rows of length 1 (a few hundred claims: dense is fine)."""
    col: dict = {}
    rows = []
    for c in claims:
        row = {}
        for stem, n in tokenize(c.text).items():
            i = index.col.get(stem)
            if i is not None:
                damp = ASKED_WEIGHT if asked is not None and asked[i] > 0 else 1.0
                row[col.setdefault(stem, len(col))] = (1 + math.log(n)) * float(index.idf[i]) * damp
        if lexicon is not None and row:
            mean = sum(row.values()) / len(row)
            for cid in lexicon.count(c.text):
                row[col.setdefault(cid, len(col))] = CONCEPT_WEIGHT * mean
        rows.append(row)
    m = np.zeros((len(claims), max(1, len(col))), dtype=np.float32)
    for r, row in enumerate(rows):
        for c, v in row.items():
            m[r, c] = v
    norm = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(norm > 0, norm, 1)


def lexrank(sim: np.ndarray) -> np.ndarray:
    """PageRank over the claims that share words (cosine >= LEXRANK_COS), scaled to a maximum of 1."""
    n = len(sim)
    links = np.where(sim >= LEXRANK_COS, sim, 0)
    np.fill_diagonal(links, 1.0)
    step = links / links.sum(axis=1, keepdims=True)
    p = np.full(n, 1 / n)
    for _ in range(50):
        p = LEXRANK_DAMPING / n + (1 - LEXRANK_DAMPING) * (p @ step)
    return p / p.max()


def pick(claims: list[Claim], sim: np.ndarray, n: int = SHOWN) -> list[Claim]:
    """The owner's kept quotes, then by MMR."""
    if not claims:
        return []
    best = max(c.score for c in claims) or 1.0
    worth = lexrank(sim) * np.array([c.score / best for c in claims])
    chosen = [i for i, c in enumerate(claims) if c.kept]
    used = Counter(claims[i].doc_id for i in chosen)
    left = [i for i in range(len(claims)) if i not in chosen]
    while left and len(chosen) < n:
        left = [i for i in left if used[claims[i].doc_id] < PER_DOC]
        if not left:
            break
        repeat = sim[np.ix_(left, chosen)].max(axis=1) if chosen else np.zeros(len(left))
        i = left[int(np.argmax(MMR_LAMBDA * worth[left] - (1 - MMR_LAMBDA) * repeat))]
        chosen.append(i)
        used[claims[i].doc_id] += 1
        left.remove(i)
    return [claims[i] for i in chosen]


def _labels(groups: list[list[Claim]], lexicon: Lexicon, names: dict[int, str], skip: set[int]) -> list[str]:
    """Each group's two most telling concepts (else words), weighted against the other groups."""
    stops = stop_words()
    concepts = [Counter(c for claim in g for c in lexicon.count(claim.text) if c not in skip) for g in groups]
    words = [Counter(w.lower() for claim in g for w in set(_WORD_RE.findall(claim.text)) if w.lower() not in stops) for g in groups]
    out: list[str] = []
    for counts, show in ((concepts, lambda c: names.get(c, "")), (words, str)):
        total = sum(counts, Counter())
        average = sum(total.values()) / max(1, len(groups))
        for i, tf in enumerate(counts):
            if len(out) <= i:
                out.append("")
            if out[i]:
                continue
            ranked = sorted((x for x in tf if tf[x] >= 2), key=lambda x: (-tf[x] * math.log(1 + average / total[x]), show(x)))
            out[i] = ", ".join(show(x) for x in ranked[:2] if show(x))
    seen: Counter = Counter()
    for i, label in enumerate(out):                 # two themes never share a heading
        label = label or "unnamed"
        seen[label] += 1
        out[i] = label if seen[label] == 1 else f"{label} ({seen[label]})"
    return out


def themes(claims: list[Claim], index: Index, lexicon: Lexicon, names: dict[int, str], *, asked: np.ndarray | None = None,
           question_concepts: set[int] = frozenset(), shown: int = SHOWN) -> list[Theme]:
    if not claims:
        return []
    v = vectors(claims, index, asked=asked, lexicon=lexicon)
    k = min(MAX_THEMES, max(MIN_THEMES, round(len(claims) / CLAIMS_PER_THEME)))
    if len(claims) <= MIN_CLAIMS * 2:
        cluster = np.ones(len(claims), dtype=int)
    else:
        u, s, _ = np.linalg.svd(v, full_matrices=False)
        x = u[:, :DIMENSIONS] * s[:DIMENSIONS]
        x = x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)
        cluster = fcluster(linkage(x, "ward"), k, criterion="maxclust")
    groups: dict[int, list[int]] = {}
    for i, g in enumerate(cluster):
        groups.setdefault(int(g), []).append(i)
    rest = [i for g in groups.values() if len(g) < MIN_CLAIMS for i in g] if len(groups) > 1 else []
    big = [g for g in groups.values() if len(groups) == 1 or len(g) >= MIN_CLAIMS]
    big.sort(key=lambda g: (-sum(sorted((claims[i].score for i in g), reverse=True)[:shown]), g[0]))
    plain = vectors(claims, index)
    asked_words = {w for c in question_concepts for w in names.get(c, "").split()}
    skip = {c for c, name in names.items() if set(name.split()) <= asked_words} | set(question_concepts)     # the question itself names no theme
    labels = _labels([[claims[i] for i in g] for g in big], lexicon, names, skip)
    out = []
    for label, g in [*zip(labels, big), *([(OTHER, sorted(rest))] if rest else [])]:
        members = [claims[i] for i in g]
        out.append(Theme(label, members, pick(members, plain[g] @ plain[g].T, shown)))
    return out
