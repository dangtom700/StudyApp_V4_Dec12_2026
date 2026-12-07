"""Tagger evaluation (docs/architecture.md "Verification").

Article hold-out (free labels): hide a random 20% of the articles that have
active-concept keywords, build profiles from the other 80%, tag the hidden
articles from their text and compare the top tags with their real keywords:
precision@5 and recall@10. Chunks starting on page 1 are left out, because
page 1 prints the keywords themselves; this also tags articles the way books
are tagged, from body text alone. Signals are computed once; every parameter
set of the grid only rescores them.

P@5 can't reach 1: an article has a median of ~2 active-concept keywords, so
the ceiling (min(5, |gold|) / 5 on average) is reported with it.

Book check: V2's hand-assigned categories for 830 books
(fuel-cell-books-hash-to-title.tsv): fuel-cell books should have a fuel-cell
concept in their top 10, control/modelling books should not.
"""
from __future__ import annotations

import csv
import itertools
import random
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from studyapp.index.rollup import IDF_POWER, broader_map, concept_weights, ranked
from studyapp.index.tagger import ChunkSignals, Params, doc_tags, load_lexicon, scan
from studyapp.use.query import load_index
from studyapp.vocab.profiles import add_rows, build_profiles, load_profiles

HOLDOUT_SHARE = 0.2


@dataclass
class HoldOut:
    gold: dict[str, set[int]]
    signals: dict[str, list[ChunkSignals]]
    wiki: set[int]
    broader: dict[int, list[int]]


@dataclass
class Score:
    params: Params
    docs: int
    p5: float
    r10: float
    ceiling5: float


def holdout_signals(conn: sqlite3.Connection, db_path: Path, index_dir: Path, *, share: float = HOLDOUT_SHARE,
                    seed: int = 0, jobs: int = 4, log=print) -> HoldOut:
    gold: dict[str, set[int]] = {}
    for doc_id, cid in conn.execute(
            "SELECT DISTINCT k.doc_id, k.concept_id FROM doc_keywords k JOIN concepts c USING (concept_id) "
            "JOIN documents d USING (doc_id) WHERE c.status = 'active' AND c.source = 'article' "
            "AND d.kind = 'article' AND d.text_status = 'ok' ORDER BY k.doc_id, k.concept_id"):
        gold.setdefault(doc_id, set()).add(cid)
    docs = sorted(gold)
    hidden = sorted(random.Random(seed).sample(docs, round(share * len(docs))))
    log(f"hold-out: {len(hidden):,} of {len(docs):,} articles with active-concept keywords")
    index = load_index(index_dir)
    profiles = build_profiles(conn, index, exclude=set(hidden))
    wiki = {c for (c,) in conn.execute("SELECT concept_id FROM concepts WHERE source = 'wikipedia' AND status = 'active'")}
    if wiki and (index_dir / "concept_profiles.npz").exists():
        saved = load_profiles(index_dir)
        profiles = add_rows(profiles, {c: saved.vector(c) for c in wiki if c in saved.row})
    del index
    sigs = dict(scan(db_path, index_dir, profiles, load_lexicon(conn), hidden, jobs=jobs, skip_first_page=True))
    sigs = {d: s for d, s in sigs.items() if s}            # no body chunks (or no page numbers): can't be judged
    return HoldOut({d: gold[d] for d in sigs}, sigs, wiki, broader_map(conn))


def evaluate(h: HoldOut, params: Params, idf_power: float = IDF_POWER) -> Score:
    """The concept prior's document frequencies come from the hidden articles
    themselves, as they come from the whole library in production (no labels used)."""
    tags_of = {d: doc_tags(sigs, params, h.wiki, h.broader)[1] for d, sigs in h.signals.items()}
    weights = concept_weights(([t.concept_id for t in tags] for tags in tags_of.values()), idf_power)
    p5 = r10 = ceiling = 0.0
    for doc_id, tags in tags_of.items():
        ranked_ids = [t.concept_id for t in ranked(tags, weights)]
        g = h.gold[doc_id]
        p5 += len(set(ranked_ids[:5]) & g) / 5
        r10 += len(set(ranked_ids[:10]) & g) / len(g)
        ceiling += min(5, len(g)) / 5
    n = max(len(h.signals), 1)
    return Score(params, len(h.signals), p5 / n, r10 / n, ceiling / n)


GRID = {"alpha": [0.0, 0.25, 0.5, 1.0, 2.0], "tau": [0.05, 0.1, 0.15, 0.2], "gamma": [0.0, 0.25, 0.5]}


def grid(h: HoldOut, base: Params = Params(), space: dict = GRID) -> list[Score]:
    """Every combination of `space` over `base`, best P@5 first (beta stays fixed:
    only alpha / beta matters for the ranking)."""
    keys = list(space)
    scores = [evaluate(h, replace(base, **dict(zip(keys, values)))) for values in itertools.product(*space.values())]
    return sorted(scores, key=lambda s: (-s.p5, -s.r10))


# --- book check ------------------------------------------------------------------

# V2's categories came from keyword counts (the TSV's fc_signal column), not by hand:
# weak-signal "fuel-cell" books include petroleum and heavy-metal handbooks. Recall is
# therefore reported per signal tier; the strong tier is the meaningful one.
SIGNAL_TIERS = ((2000, None), (1000, 2000), (0, 1000))


@dataclass
class BookCheck:
    fuel_books: int
    fuel_hits: int           # fuel-cell books with a fuel-cell concept in their top `top`
    control_books: int
    control_false: int       # control/modelling books with one
    tiers: list[tuple[int, int | None, int, int]]    # (signal from, to, hits, books)


def fuel_cell_concepts(conn: sqlite3.Connection) -> set[int]:
    """Every active concept about fuel cells: a label containing "fuel cell", or a fuel-cell acronym."""
    return {c for (c,) in conn.execute(
        "SELECT DISTINCT l.concept_id FROM concept_labels l JOIN concepts c USING (concept_id) "
        "WHERE c.status = 'active' AND (l.label LIKE '%fuel cell%' OR (l.kind = 'acronym' AND l.label IN "
        "('pemfc', 'sofc', 'dmfc', 'mfc', 'pafc', 'mcfc', 'htpemfc')))")}


def import_fuel_cell_books(conn: sqlite3.Connection, tsv: Path | None) -> int:
    """V2's labelled books (fuel-cell-books-hash-to-title.tsv: sha256, category,
    fc_signal, title, ...) -> fuel_cell_books. Idempotent. Returns rows added
    or changed; the caller commits."""
    if tsv is None or not tsv.is_file():
        return 0
    with tsv.open(encoding="utf-8", newline="") as f:
        rows = [(r["sha256"].strip().lower(), r["category"], int(r["fc_signal"]) if r.get("fc_signal") else None,
                 (r.get("title") or "").strip() or None) for r in csv.DictReader(f, delimiter="\t")]
    before = conn.total_changes
    conn.executemany(
        "INSERT INTO fuel_cell_books(doc_id, category, fc_signal, title) VALUES (?,?,?,?) "
        "ON CONFLICT(doc_id) DO UPDATE SET category = excluded.category, fc_signal = excluded.fc_signal, "
        "title = excluded.title WHERE (category, fc_signal, title) IS NOT (excluded.category, excluded.fc_signal, "
        "excluded.title)", rows)
    return conn.total_changes - before


def book_check(conn: sqlite3.Connection, fuel_concepts: set[int], top: int = 10) -> BookCheck:
    """Against V2's labelled books (table fuel_cell_books, `studyapp import-legacy`)."""
    rows = conn.execute("SELECT doc_id, category, fc_signal FROM fuel_cell_books ORDER BY doc_id").fetchall()
    tagged = {d for (d,) in conn.execute("SELECT DISTINCT doc_id FROM doc_concepts")}
    r = BookCheck(0, 0, 0, 0, [])
    by_tier = {t: [0, 0] for t in SIGNAL_TIERS}
    for doc_id, category, fc_signal in rows:
        if doc_id not in tagged:
            continue
        ranked = {c for (c,) in conn.execute(
            "SELECT t.concept_id FROM doc_concepts t LEFT JOIN concept_stats s USING (concept_id) "
            "WHERE t.doc_id = ? AND t.origin = 'inferred' "
            "ORDER BY t.score * coalesce(s.weight, 1) DESC LIMIT ?", (doc_id, top))}
        has = bool(ranked & fuel_concepts)
        if "fuel-cell" in category:
            r.fuel_books += 1
            r.fuel_hits += has
            signal = fc_signal or 0
            for lo, hi in SIGNAL_TIERS:
                if signal >= lo and (hi is None or signal < hi):
                    by_tier[(lo, hi)][0] += has
                    by_tier[(lo, hi)][1] += 1
                    break
        else:
            r.control_books += 1
            r.control_false += has
    r.tiers = [(lo, hi, hits, n) for (lo, hi), (hits, n) in by_tier.items()]
    return r
