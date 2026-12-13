# Temporal views: concept trends

Third of the six features agreed on 2026-12-13 (order and aim: [coverage report design](2026-12-13-coverage-report-design.md)).

## Why, and what the data allows

The idea was concept frequency by year: "what was hot when", first appearances, rising and falling. The
library's own articles can't support decades:

| Published | Articles |
|---|---|
| 2025–2026 | 95% |
| before 2023 | ~700 |

There are also artefacts: 99 "2004" articles with no journal. First appearances would all fall in 2024–2025.

## Options shown to the owner

- **A. Recent trends:** half-years by accepted date, 2023 onwards. **Chosen.**
- **B. The long view through the works articles cite.** Not chosen, but possible later.
- **C. When concepts entered the owner's library.** Not possible: everything was re-ingested on 2026-12-04.

The owner also chose to stack the branch on `feature/acquisition-list`, so the trends note goes into the
`reports` stage.

## Design

- **Signal:** author keywords (`doc_keywords`), one count per article and concept, minus the owner's
  rejected tags.
- **Date:** the accepted date, else the received date. Each article goes into a half-year from 2023H1;
  earlier ones count as `before`, and ones with a year only as `undated`.
- **Share** = a concept's articles in a half-year ÷ the dated articles with any keyword in it. The library
  grew from ~150 to ~2,400 articles a half-year, so counts alone would make everything rise.
- **Change** = log2((recent share + 0.001) ÷ (base share + 0.001)), comparing the last 2 half-years with the
  4 before them.
  - Rising: ≥ +1. Falling: ≤ −1.
  - New: no dated article before the recent window, and ≥ 5 in it.
  - Sparse: < 8 in both windows.
- **The running half-year** is marked `*`. Text sparklines are scaled to each concept's own peak, with the
  shares printed beside them (dataviz: plot the data you have; mark the partial period).
- **Output:** `studyapp trends` (read-only; `--concept`, `--list`, `--csv`) and `notes/reports/trends.md`
  (rising, falling and new, top 50 each).

## Calls made while building

- **The trends note works with fewer half-years than the window.** Found by the coverage and acquisitions
  tests, whose fixtures have no dated articles.
- **Ranking: change weighted by volume** (owner, after the first run). By change alone the lists began with
  concepts on a handful of articles (pyrite, 10 now / 0 before, above real time control, 21 / 4). Rising
  and falling now rank by `strength` = |log2 change| x log2(1 + the articles on the side that moved: recent
  when rising, base when falling). Large language model (34 / 9) moved up to 4th, and artificial neural network
  (23 / 41) to 3rd falling. Dunning's G2 (the usual keyness statistic) was tried and left out: it keeps the 0 to 10
  concepts on top, since from 0 is strong evidence. Who is rising or falling did not change.

## First run (2026-12-13)

8 half-years, 155 → 2,463 articles (497 earlier, 330 with a year only).

- **Rising (26):** graph neural network, attention mechanism, knowledge graph, real-time control, and the
  recent batch of mineral-processing downloads (pyrite, flotation separation).
- **Falling (18):** supercapacitor, solar energy, catalyst layer.
- **New:** 45.
- **PEM fuel cell:** 25 → 81 articles but 16% → 3% of them, so steady (×0.6).
- **Large language model:** rising (×2.2).

The trends are in what the owner collects, which is not necessarily the field.
