# Acquisition list

Second of the six features agreed on 2026-12-13 (order and aim: [coverage report design](2026-12-13-coverage-report-design.md)).

## Why

`studyapp missing` already lists the papers the library cites most but doesn't have, ordered only by how many
documents cite them and labelled by a citing reference's raw text. The owner wants a list to buy from: ranked
so that papers their core topics rely on come first, with a proper title, venue and authors.

## Decisions (owner)

- **Ranking:** papers cited from the library's **core topics** count more. The owner chose this over ranking
  gap-fillers from thin topics. Thin topics still show as a marker.
- **Crossref online, cached in the DB**, respecting `--offline`. No offline dump: the OpenAlex snapshot alone
  is hundreds of GB.

## Design

- **Score:** Σ over citing documents of `0.25 + 0.75 × centrality(doc)`.
  - `centrality(doc)` is the mean core-ness of the document's top 5 concepts (owner-rejected tags left out).
  - `core-ness(concept)` is `log1p(substantive documents)` over the largest such value, with "substantive"
    as in the coverage report.
  - In-degree dominates; the centrality term moves papers within a band of similar citer counts.
- **Per paper:** the concepts at least 2 of its citers share (top 3); *thin* for those coverage flags
  `no-book`; the Crossref record, or else the median-length citing reference; *maybe in the library*.
- **Crossref:** `GET /works?filter=doi:a,doi:b,…&rows=20&select=…`.
  - Crossref ORs repeated filters and leaves out DOIs it doesn't know. Checked live on 2026-12-13 with
    LeCun *Deep learning*, LSTM and a made-up DOI.
  - At most 1 request/s, through the Wikipedia client (`api_url` parameter added). The User-Agent is the
    generic one, so no email goes out.
  - Cached in `crossref_works` (schema v16), found or not. A failed request caches nothing; `--force` asks
    again.
- **Commands:**
  - `crossref` (🔒, writes the cache; a pipeline stage before `reports`, skipped by `--offline`)
  - `acquisitions` (read-only; `--csv` writes every paper)
  - `reports --min N` adds `notes/reports/acquisitions.md` (top 200)

## Calls made while building

- **Maybe in the library:** the Crossref title is matched against library titles of the **same kind**
  (`journal-article` → article, book types → book). Library titles are matched as they are, as the title
  inside a library-genesis download name (`Authors - Title (2021, Publisher) - libgen.li`), and without a
  subtitle. Words are normalized and need at least 2. Book chapters are not matched.
- **`missing()` now counts `count(*)` instead of `count(DISTINCT src_doc)`.** They are equal because
  `(src_doc, cited_doi)` is the key, and the query is answered from the covering index: 17 s → 1 s on the
  real library.
- **Read-only commands opened on a v15 DB** see an empty Crossref cache: they can't migrate it.

## Trial on the real library (2026-12-13, before any Crossref lookup, during a pipeline run)

3,854 papers cited by ≥ 5 documents. Top 3: *Deep learning* (78 citers), *Long Short-Term Memory* (77),
*Random Forests* (61). The fuel-cell field's *Designing the next generation of PEM fuel cells* is 12th.
23 papers are cited from thin topics. The report links resolve to vault notes, except concepts created since
the last `export`.
