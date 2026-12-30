"""Stages 6 and 8: connections nobody in the library has written about yet (`studyapp ideas`).

Swanson's ABC: papers join A with B, others join B with C, none joins A with
C. The graph's nodes are concepts, an edge is an article whose authors chose
both as keywords (one per DOI). A candidate A-C has no edge and isn't a pair
the vocabulary already relates (broader, narrower, or one label inside the
other).

Two things are shown apart, never mixed into one number:
- plausibility: Adamic-Adar over the bridges B, which counts a rare bridge
  more than a hub. `evaluate` (the time split) is where this choice comes from;
- novelty: a pair without a shared keyword list is often well known, so the
  passages that name or are tagged with both are counted (`together`), and at
  KNOWN_TOGETHER the pair is left out as known.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

MIN_DOCS = 3                # keyword articles a concept needs
HUB_SHARE = 0.01            # the most connected concepts are no bridges
KNOWN_TOGETHER = 10         # passages with both concepts: a known connection, not an idea
SPLIT_YEAR = 2026


@dataclass
class Graph:
    concept_ids: list[int]
    at: dict[int, int]
    df: np.ndarray              # articles per concept
    pairs: np.ndarray           # articles with both (diagonal 0)
    hubs: np.ndarray            # mask


@dataclass
class Idea:
    a: int
    c: int
    plausibility: float
    bridges: list[tuple[int, float]]                    # (concept, its share of the plausibility), best first
    together: int = 0                                   # passages with both (full text counted up to KNOWN_TOGETHER)
    verdict: str | None = None                          # keep | drop: the owner's
    quotes: list = field(default_factory=list)          # (bridge, Claim, Claim), filled for a note


def _rows(conn: sqlite3.Connection) -> list[tuple[str, int, int | None]]:
    """(article, concept, year), one article per DOI, rejected tags left out."""
    first: dict[str, str] = {}
    skip, years = set(), {}
    for d, doi, accepted, received, year in conn.execute(
            "SELECT d.doc_id, lower(d.doi), m.accepted, m.received, m.year FROM documents d "
            "LEFT JOIN article_meta m USING (doc_id) WHERE d.kind = 'article' ORDER BY d.doc_id"):
        if doi and first.setdefault(doi, d) != d:
            skip.add(d)
        day = accepted or received
        years[d] = int(day[:4]) if day and day[:4].isdigit() else year
    return [(d, c, years[d]) for d, c in conn.execute(
        "SELECT DISTINCT k.doc_id, k.concept_id FROM doc_keywords k JOIN concepts c USING (concept_id) "
        "WHERE c.status = 'active' AND c.source = 'article' AND NOT EXISTS (SELECT 1 FROM tag_review r "
        "WHERE r.doc_id = k.doc_id AND r.concept_id = k.concept_id AND r.verdict = 'reject')")
        if d in years and d not in skip]


def _incidence(rows, at: dict[int, int]) -> tuple[np.ndarray, dict[str, int]]:
    docs = {d: i for i, d in enumerate(dict.fromkeys(d for d, _, _ in rows))}
    m = np.zeros((len(docs), len(at)), dtype=np.float32)
    for d, c, _ in rows:
        if c in at:
            m[docs[d], at[c]] = 1
    return m, docs


def build_graph(rows, min_docs: int = MIN_DOCS) -> Graph:
    count = Counter(c for _, c, _ in rows)
    ids = sorted(c for c, n in count.items() if n >= min_docs)
    at = {c: i for i, c in enumerate(ids)}
    m, _ = _incidence(rows, at)
    pairs = m.T @ m
    df = np.diag(pairs).copy()
    np.fill_diagonal(pairs, 0)
    degree = (pairs > 0).sum(axis=1)
    n_hubs = int(len(ids) * HUB_SHARE)
    hubs = np.zeros(len(ids), dtype=bool)
    if n_hubs:
        hubs[np.argsort(-degree, kind="stable")[:n_hubs]] = True
    return Graph(ids, at, df, pairs, hubs)


def bridge_weights(g: Graph) -> np.ndarray:
    """1 / ln(degree) per concept as a bridge; hubs carry nothing."""
    degree = (g.pairs > 0).sum(axis=1)
    return np.where(g.hubs, 0, 1 / np.log(np.maximum(degree, 3))).astype(np.float32)


def related_labels(a: str, b: str) -> bool:
    """One label holds the other's words ("fuel cell", "PEM fuel cell")."""
    x, y = set(a.split()), set(b.split())
    return x <= y or y <= x


def scores(g: Graph) -> dict[str, np.ndarray]:
    """Every pair's scores: `bridges` (Adamic-Adar without hubs) and the baseline
    it has to beat, `popularity`: both concepts are common."""
    linked = (g.pairs > 0).astype(np.float32)
    bridges = (linked * bridge_weights(g)) @ linked
    np.fill_diagonal(bridges, 0)
    return {"popularity": np.outer(g.df, g.df), "bridges": bridges}


def _vague(conn: sqlite3.Connection) -> set[int]:
    """Concepts known only by single words ("review", "measurement"): the tagger never
    matches those in text, so whether a pair is new can't be checked, and they make no idea."""
    names: dict[int, list[tuple[str, str]]] = {}
    for c, label, kind in conn.execute("SELECT concept_id, label, kind FROM concept_labels"):
        names.setdefault(c, []).append((label, kind))
    return {c for c, ls in names.items() if all(" " not in label and kind != "acronym" for label, kind in ls)}


def passages_with_both(conn: sqlite3.Connection, a: int, c: int, limit: int = 0) -> list[int]:
    """Chunks whose text names both concepts (full-text search, by their commonest labels)."""
    from studyapp.synth.evidence import _any
    from studyapp.synth.question import names
    x, y = _any(names(conn, a)), _any(names(conn, c))
    if not x or not y:
        return []
    return [r for (r,) in conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT ?",
                                       (f"({x}) AND ({y})", limit or -1))]


def ideas(conn: sqlite3.Connection, seeds: list[int], *, target: int | None = None, top: int = 10, graph: Graph | None = None) -> list[Idea]:
    """Candidates A-C for the seed concepts A, the best bridged first (`target`: only that C,
    whatever is known about the pair). Dropped ideas stay out."""
    g = graph or build_graph(_rows(conn))
    labels = dict(conn.execute("SELECT concept_id, pref_label FROM concepts"))
    near = {frozenset(p) for p in conn.execute("SELECT src, dst FROM concept_relations WHERE rel = 'broader'")}
    verdicts = {(a, b): v for a, b, v in conn.execute("SELECT a, b, verdict FROM idea_review")} if _has_reviews(conn) else {}
    bridged = scores(g)["bridges"]
    vague = _vague(conn)
    weight = bridge_weights(g)
    out: list[Idea] = []
    seen: set[tuple[int, int]] = set()
    for a in dict.fromkeys(seeds):
        if a not in g.at:
            continue
        i = g.at[a]
        together = _together(conn, a)
        picked = 0
        for j in np.argsort(-bridged[i], kind="stable") if target is None else [g.at[target]] if target in g.at else []:
            c, key = g.concept_ids[j], tuple(sorted((a, g.concept_ids[j])))
            if picked >= top or (target is None and bridged[i, j] <= 0):
                break
            if c == a or key in seen:
                continue
            if target is None and (g.pairs[i, j] or g.hubs[j] or frozenset(key) in near or verdicts.get(key) == "drop"
                                   or c in vague
                                   or related_labels(labels[a], labels[c]) or together.get(c, 0) >= KNOWN_TOGETHER):
                continue
            both = np.flatnonzero((g.pairs[i] > 0) & (g.pairs[j] > 0) & (weight > 0))
            if target is None and len(both) < 2:
                continue
            n_together = max(together.get(c, 0), len(passages_with_both(conn, a, c, KNOWN_TOGETHER)))
            if target is None and n_together >= KNOWN_TOGETHER:
                continue
            # a bridge is worth showing when both halves are well documented
            best = sorted(both, key=lambda b: (-weight[b] * min(g.pairs[i, b], g.pairs[j, b]), g.concept_ids[b]))[:4]
            out.append(Idea(a, c, float(bridged[i, j]), [(g.concept_ids[b], float(weight[b])) for b in best],
                            n_together, verdicts.get(key)))
            seen.add(key)
            picked += 1
    return sorted(out, key=lambda x: (-x.plausibility, x.a, x.c))[:top]


def _has_reviews(conn: sqlite3.Connection) -> bool:
    """False on a database not migrated to v24 yet: the readers work on it all the same."""
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'idea_review'").fetchone() is not None


def _together(conn: sqlite3.Connection, a: int) -> dict[int, int]:
    """concept -> passages tagged with it and with `a`."""
    return dict(conn.execute(
        "SELECT o.concept_id, count(*) FROM doc_concepts d JOIN chunks c ON c.doc_id = d.doc_id "
        "JOIN chunk_concepts x ON x.chunk_id = c.chunk_id AND x.concept_id = d.concept_id "
        "JOIN chunk_concepts o ON o.chunk_id = c.chunk_id WHERE d.concept_id = ? AND d.origin = 'inferred' "
        "GROUP BY o.concept_id", (a,)))


# --- the time split ------------------------------------------------------------------------

@dataclass
class SplitResult:
    before: int                 # articles the graph was built from
    after: int
    pairs: int                  # candidates: no link before
    links: int                  # ... that got one afterwards
    seeds: int                  # concepts with at least MIN_NEW new links
    rows: list[tuple[str, float, float, float, float]]      # (score, P@100, P@1000, matched AUC, P@10 per seed)


MIN_NEW = 5
MATCHED = 20


def evaluate(conn: sqlite3.Connection, year: int = SPLIT_YEAR) -> SplitResult:
    """Build the graph from the articles before `year` and see which scores find
    the links that first appear in `year`. `matched AUC` compares each new link
    with pairs of the same popularity that stayed unlinked: 0.5 is chance, and it is the
    only column popularity can't win. Known limit: the vocabulary was built from all years."""
    rows = _rows(conn)
    old, new = [r for r in rows if r[2] and r[2] < year], [r for r in rows if r[2] == year]
    g = build_graph(old)
    m, docs = _incidence(new, g.at)
    later = m.T @ m
    i, j = np.nonzero(np.triu(g.pairs == 0, 1))
    y = later[i, j] > 0
    s = scores(g)
    pop = s["popularity"][i, j]
    order = np.argsort(pop, kind="stable")
    place = np.empty(len(order), dtype=np.int64)
    place[order] = np.arange(len(order))
    hits = np.flatnonzero(y)
    rng = np.random.default_rng(0)
    span = max(1, min(2000, len(order) // 20))
    other = order[np.clip(place[hits][:, None] + rng.integers(-span, span + 1, (len(hits), MATCHED)), 0, len(order) - 1)]
    fair = ~y[other]
    fresh = (later > 0) & (g.pairs == 0)
    np.fill_diagonal(fresh, False)
    seeds = np.flatnonzero(fresh.sum(axis=1) >= MIN_NEW)
    out = []
    for name, score in s.items():
        v = score[i, j]
        ranked = y[np.argsort(-v, kind="stable")]
        wins = (v[hits][:, None] > v[other]) + 0.5 * (v[hits][:, None] == v[other])
        per_seed = []
        for a in seeds:
            open_ = np.flatnonzero((g.pairs[a] == 0) & (np.arange(len(g.df)) != a))
            top = open_[np.argsort(-score[a, open_], kind="stable")[:10]]
            per_seed.append(fresh[a, top].mean())
        out.append((name, float(ranked[:100].mean()), float(ranked[:1000].mean()), float(wins[fair].mean()) if fair.any() else 0.5,
                    float(np.mean(per_seed)) if per_seed else 0.0))
    return SplitResult(len({d for d, _, _ in old}), len(docs), len(i), int(y.sum()), len(seeds), out)
