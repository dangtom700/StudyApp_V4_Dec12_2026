"""Temporal views: which concepts are rising, falling or new in the articles
you collect (`studyapp trends`; vault note: use/export_reports.py).

The library's articles are recent (95% published 2025-2026, 2026-12-13), so
decade-long trends can't come from their own dates: the window is half-years
from FIRST_PERIOD on, dated by an article's accepted date, else its received
date. Earlier ones are counted as `before`; ones with a year only can't be
placed in a half-year and are `undated`, as are dates after today (a typo such
as 2062 stretched the window and made nearly every concept falling).

A concept's articles are those with it as an author keyword (what the field
chose to call the work), minus the owner's rejected tags. Its share of a
half-year is those articles over the half-year's dated articles (those with any
active keyword), so the library growing faster lately doesn't read as every
concept rising. `change` = log2 of the share over the last RECENT half-years
against the BASE before them: rising at >= +1 (doubled), falling at <= -1.
A concept with no dated article before the recent window and >= NEW_MIN in it
is new; one with fewer than MIN_ARTICLES in the two windows is sparse. A
half-year that ends after today is partial, and marked so. Reads only.

The rising and falling lists rank by `strength` = change x log2(1 + the
articles on the side that moved: recent when rising, base when falling), so x2.5
on 21 articles ranks above x3 on 10 (owner, 2026-12-13): by change alone, the
top of each list was concepts with a handful of articles.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from datetime import date

FIRST_PERIOD = "2023H1"
RECENT = 2                  # half-years in the recent window
BASE = 4                    # half-years before it, compared with
MIN_ARTICLES = 8            # in recent + base, to call a trend
NEW_MIN = 5                 # recent articles, for a new concept
SMOOTH = 1e-3               # added to both shares: a 0 share doesn't make an infinite change
_BLOCKS = "▁▂▃▄▅▆▇█"


def half_year(day: str | None) -> str | None:
    """'2025-08-14' -> '2025H2'; None for a missing or year-only date."""
    if not day or len(day) < 7 or not day[:4].isdigit() or not day[5:7].isdigit():
        return None
    return f"{day[:4]}H{1 if int(day[5:7]) <= 6 else 2}"


def _next(period: str) -> str:
    year, h = int(period[:4]), period[-1]
    return f"{year}H2" if h == "1" else f"{year + 1}H1"


def _ends(period: str) -> date:
    return date(int(period[:4]), 6, 30) if period.endswith("H1") else date(int(period[:4]), 12, 31)


def sparkline(values: list[float]) -> str:
    """One block per value, scaled to the largest (a flat zero line is all ▁)."""
    top = max(values, default=0.0)
    return "".join(_BLOCKS[round(v / top * (len(_BLOCKS) - 1)) if top else 0] for v in values)


@dataclass
class ConceptTrend:
    concept_id: int
    label: str
    counts: list[int]           # articles per half-year
    shares: list[float]         # ... over the half-year's dated articles
    first: str | None           # the earliest dated article's date (also before the window)
    recent: int = 0             # articles in the recent window
    base: int = 0               # ... and in the base window
    change: float = 0.0         # log2(recent share / base share)
    status: str = "sparse"      # rising | falling | new | steady | sparse

    @property
    def strength(self) -> float:
        """The change, weighted by the articles on the side that moved (the ranking of rising and falling)."""
        return abs(self.change) * math.log2(1 + (self.recent if self.change >= 0 else self.base))


@dataclass
class Trends:
    periods: list[str]
    articles: list[int]         # dated articles per half-year
    before: int = 0             # dated before FIRST_PERIOD
    undated: int = 0            # a year only, or no date
    partial: str | None = None  # the half-year still running, if any
    concepts: list[ConceptTrend] = field(default_factory=list)

    def listed(self, status: str) -> list[ConceptTrend]:
        """rising and falling: strongest first; new: most recent articles first; others: most articles first."""
        chosen = [t for t in self.concepts if t.status == status]
        key = {"rising": lambda t: (-t.strength, t.label), "falling": lambda t: (-t.strength, t.label),
               "new": lambda t: (-t.recent, t.label)}.get(status, lambda t: (-t.recent - t.base, t.label))
        return sorted(chosen, key=key)


def trends(conn: sqlite3.Connection, today: date | None = None) -> Trends:
    today = today or date.today()
    now = half_year(today.isoformat())

    def placed(day: str | None) -> bool:
        p = half_year(day)
        return p is not None and p <= now
    rejected = {(d, c) for d, c in conn.execute("SELECT doc_id, concept_id FROM tag_review WHERE verdict = 'reject'")}
    labels = dict(conn.execute("SELECT concept_id, pref_label FROM concepts WHERE status = 'active'"))
    dated: dict[str, str] = {}                  # doc -> its date
    undated = set()
    for doc_id, accepted, received in conn.execute(
            "SELECT m.doc_id, m.accepted, m.received FROM article_meta m JOIN documents d USING (doc_id) "
            "WHERE d.kind = 'article'"):
        day = accepted if placed(accepted) else received if placed(received) else None
        if day:
            dated[doc_id] = day
        else:
            undated.add(doc_id)
    uses: dict[int, set[str]] = {}
    keyworded: set[str] = set()
    for doc_id, cid in conn.execute("SELECT DISTINCT doc_id, concept_id FROM doc_keywords WHERE concept_id IS NOT NULL"):
        if cid in labels and (doc_id, cid) not in rejected:
            uses.setdefault(cid, set()).add(doc_id)
            keyworded.add(doc_id)

    in_use = {d: half_year(day) for d, day in dated.items() if d in keyworded}
    last = max(in_use.values(), default=FIRST_PERIOD)
    periods = [FIRST_PERIOD]
    while periods[-1] < last:
        periods.append(_next(periods[-1]))
    index = {p: i for i, p in enumerate(periods)}
    articles = [0] * len(periods)
    before = 0
    for p in in_use.values():
        if p in index:
            articles[index[p]] += 1
        else:
            before += 1
    out = Trends(periods, articles, before, len(undated & keyworded),
                 periods[-1] if _ends(periods[-1]) >= today else None)

    recent_idx = range(max(0, len(periods) - RECENT), len(periods))
    base_idx = range(max(0, len(periods) - RECENT - BASE), max(0, len(periods) - RECENT))
    total = lambda idx, counts: sum(counts[i] for i in idx)            # noqa: E731
    for cid, docs in uses.items():
        counts = [0] * len(periods)
        for d in docs:
            p = in_use.get(d)
            if p in index:
                counts[index[p]] += 1
        days = sorted(dated[d] for d in docs if d in dated)
        t = ConceptTrend(cid, labels[cid], counts,
                         [c / n if n else 0.0 for c, n in zip(counts, articles)], days[0] if days else None,
                         total(recent_idx, counts), total(base_idx, counts))
        share = lambda idx: total(idx, counts) / (total(idx, articles) or 1)      # noqa: E731
        t.change = math.log2((share(recent_idx) + SMOOTH) / (share(base_idx) + SMOOTH))
        earlier = sum(1 for d in docs if d in dated and in_use.get(d, "") < periods[recent_idx[0]])
        if earlier == 0 and t.recent >= NEW_MIN:
            t.status = "new"
        elif t.recent + t.base < MIN_ARTICLES:
            t.status = "sparse"
        else:
            t.status = "rising" if t.change >= 1 else "falling" if t.change <= -1 else "steady"
        out.concepts.append(t)
    out.concepts.sort(key=lambda t: t.label)
    return out
