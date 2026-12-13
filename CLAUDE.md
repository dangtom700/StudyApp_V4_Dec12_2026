# StudyApp V4

One Python pipeline for ~9,400 books and ~9,200 articles: concepts are learned from article keywords and used to tag book chunks. Design: [docs/architecture.md](docs/architecture.md). Commands and the owner's workflow: [docs/usage.md](docs/usage.md). Lessons about the data and the code (read before changing an area): [docs/findings.md](docs/findings.md). Overview for visitors: [README.md](README.md).

## Status (2026-12-06)

The V2/V3 workflow (dedupe → compress → hash → ingest → query) is **built and tested**, plus three features V2/V3 never had: article metadata, a citation graph, and a passage locator. **M0–M4 are done on the full library** (search index built, vault exported, recommendations stored, prompt reading lists in the vault; 209 tests). V2 and V3 have been deleted and everything V4 kept from them is in the DB; `legacy/` was deleted (2026-12-05).

| Stage | Module | State |
|---|---|---|
| ingest articles | `ingest/pdf.py` | **Done**: 9,158 extracted, 0 failed; 143,314 pages, 101,922 chunks, all with page spans. +441 new downloads on 2026-12-06 (171 duplicates): **9,597 articles**, 107,043 chunks |
| ingest books | `ingest/pdf.py` | **Done** (2026-12-04): 9,355 extracted, 0 failed; +24 on 2026-12-06 (10 duplicates): **9,425 books**. Library: **19,022 documents, 3.31 M pages, 1.28 M chunks** |
| ingest fallback | (removed) | **Done**: 44 books with no PDF were inserted from V2 text (`text_source 'v2'`, no pages). The module is gone; if such a PDF turns up, `ingest` replaces the text with paged PDF text |
| titles | `ingest/titles.py` | **Done**: 331 books had no download name; 324 titled from PDF metadata, 7 from the first page (`derived_titles`). **Article full titles** (done 2026-12-05): ScienceDirect download names cut the title at ~50–60 chars; the PDF Title field completed **8,640 of 9,142**; 472 have no metadata title, 30 disagree with their name (DOI-only metadata, `[formula omitted]`, a RETRACTED prefix dropped) and keep it. Used only when it matches the cut name (`identity.completes`); `add articles` does it for new downloads |
| vectors | `corpus/vectors.py` | **Done**: 19,022 documents × 1.01 M stems, 31.9 M nonzeros |
| query | `use/query.py` | Built. A trial on 1,221 documents gave sensible rankings in 40–110 ms |
| dedupe / sweep | `prep/dedupe.py` | Built and tested. Duplicates are **deleted** since 2026-12-06 (were moved to `_duplicates/`), name recorded first; a filename or fuzzy match is overruled when the two DOIs differ (the 2026-12-06 run: all 171 filename matches had the keeper's DOI). `sweep` (library duplicates, report only) needs the fingerprints, after the books finish |
| compress | `prep/compress.py` | Built. Tested with the real Ghostscript 10.07. The V2/V3 ledgers are in `compression_log` (`import-legacy`). A hash-named file is never compressed twice (236 V2 books whose size changed after V2 logged them are skipped); an incoming name is skipped only at its logged size |
| hash | `prep/hashing.py` | Built and tested |
| enrich: metadata | `ingest/article_meta.py` | Built and tested. Read-only trial on 9,156 articles: journal 95%, year 99.9%, abstract 97%, keywords 97.5% (median 5; 29k distinct, 2.2k in ≥3 articles) |
| enrich: citations | `corpus/citations.py` | **Done** on all documents (books too): 952,535 cited DOIs from 12,689 documents (2026-12-06). As of 2026-12-05: **1,244 in-library links**; **3,487 missing papers cited by ≥5** of yours (top: LeCun *Deep learning* 72, LSTM 62, Random Forests 58) |
| passages | `use/passages.py` | Built and tested. Best page + snippet per hit, ~20 ms per document; skips reference lists and the title block |
| M1 vocabulary | `vocab/` (normalize, acronyms, cluster, hierarchy, build) | **Done** (`studyapp vocab`, same as the trial): 45,266 keyword uses → 27,300 concepts, **2,248 active** (2026-12-06 run: **2,350 active**); all PEMFC variants in one concept (460 articles), `fuel cell` separate (broader); no labels ≤2 chars; no false merges among 29 multi-head clusters |
| M2 profiles + definitions | `vocab/` (profiles, definitions, wikipedia, define) | **Done**. Two stages (2026-12-06): `studyapp profiles` (~3 min: article and Wikipedia concept profiles, the Wikipedia concepts; all `tag` needs) and `studyapp define` (16 min with `--jobs 10` on 2026-12-06, ~25 min with 4: mined definitions, Wikipedia leads; runs `profiles` first). Last full run (2026-12-06): **72.2% of active concepts have a mined definition** (1,696/2,350; target ≥70%), 77.1% with a Wikipedia lead as fallback. Primary definitions: 1,630 mined (mostly from books), 182 Wikipedia. Hand spot-check (2026-12-05): ~21/30 good. wiki_topics: 65 merged into article concepts (all by label), 1,960 kept as Wikipedia concepts |
| M3 tagging | `index/` (tagger, rollup, evaluate, review) | **Done**: all 19,022 documents (retagged 2026-12-06); 6.1 M chunk tags, 549k inferred + 18.6k author document tags. Measured 2026-12-05, not rerun: article hold-out: **P@5 0.248** (ceiling 0.472: hidden articles have ~2 active-concept keywords; target 0.4), **R@10 0.655**. Book check (`eval --books`, 23 fuel-cell concepts): fuel-cell books with V2 signal ≥2000 have one in their top 10 in **26/31** (top 30: 30/31); control books 9/705 false positives. `REVIEW_BANDS` calibrated. 16 min for the library with `--jobs 10` (2026-12-06) |
| M4 search | `corpus/fts.py`, `use/search.py` | **Done** (2026-12-05): 18,557 documents, 1,271,321 chunks, ~55 min; contentless FTS5 (schema v10) added 2.1 GB. 2026-12-06: 465 new documents (9,573 chunks) indexed in 5.5 min; DB 24.5 GB. A search takes a few seconds including conda start-up. A quoted argument is a phrase. BM25 per chunk, best page and sentence per document, concept facets, `--concept/--kind/--year` filters; a document matching only in its reference list ranks last |
| M4 concept pages | `use/concepts.py` | `studyapp concept` lists top books and articles (with page, author keyword / via narrower), owner verdicts applied |
| M4 recommendations | `index/related.py`, `use/recommend.py` | **Done, stored** (2026-12-06, schema v14): `studyapp related` scores every pair on text cosine + shared concepts (IDF-weighted) + citations and stores, per document and kind, the best **30 scoring ≥ 0.25** in `doc_related`: **996,761 pairs** (320 near-copy) in **3.7 min**; a rerun on an unchanged library says "current" in seconds. `recommend` only reads: ~4 ms per seed (~0.2 s with the staleness check), against ~0.4 s plus a 128 MB index load before. Ratings, read status and MMR are applied when reading. Top-10s agree **91%** with the old live code (50 seeds). `export --related 10` took 11.4 min for the whole vault (was ~3 h on top of the export) |
| M4 Obsidian export | `use/export_obsidian.py` | **Done**: `<STUDYAPP_ROOT>/notes` (= `../notes`), 4,310 concept + 9,425 book + 9,597 article notes (2026-12-06, 12.5 min); 427k links, 0 broken, 0 orphans as of 2026-12-05. Relative markdown links, aliases in frontmatter, owner text below the marker kept, unchanged files not rewritten |
| prompt reading lists | `use/prompts.py`, `use/export_prompts.py` | **Done** (2026-12-06, schema v15): replaces V2/V3's `prompts/main.py`. The 31 prompts live in `../notes/prompts/` (owner notes, never written); `studyapp prompts` writes `prompts/results/<name>.md`: 30 books + 30 articles, each with matching sections, shared concepts and the best page (top 10). Ranking: damped prompt TF-IDF (stems in <5 documents dropped, term weights capped at the 0.8 quantile) + section coverage + prompt concepts + **title match**, weights from `--eval --grid`. Ticks `[x]`/`[-]` are read back into `prompt_judgments` (owner data) before each run; `[-]` leaves the list. The V2/V3 results are in `prompt_baseline` (top 50 each, 3,100 rows) and their top 10 missing from a list are shown for judging; the two curated lists are imported as judgements (75/81, 25/27 matched). On them, recall@30 for test engineer: books 0.12 → **0.25**, articles 0.09 → 0.16 (V2/V3 0.34 / 0.28, but the lists were picked from V2/V3's output). ~2 min for 31 prompts (ranking 28 s, the rest best pages) |
| concept coverage | `use/coverage.py`, `use/export_reports.py` | **Built and tested** (2026-12-13): `studyapp coverage` (read-only) ranks active concepts by keyword demand against substantive supply (books + ½ × articles the tagger found it in; substantive = author keyword, ≥3 tagged chunks, owner-accepted, or substantive for a narrower concept) and flags `wiki-only` / `no-definition` / `no-book` / `few-sources`; `studyapp reports` (🔒) writes `notes/reports/coverage.md`. ~10 s. First of six features agreed with the owner: [design](docs/superpowers/specs/2026-12-13-coverage-report-design.md) |
| acquisition list | `corpus/crossref.py`, `use/acquisitions.py` | **Built and tested** (2026-12-13, schema v16): `studyapp crossref` (🔒, online) looks up the missing papers cited by ≥5 documents, 20 DOIs per Crossref request, cached in `crossref_works` (asked once; `--force` asks again; `--offline` asks nothing). `studyapp acquisitions` (read-only) ranks them by Σ over citers of 0.25 + 0.75 × the citer's core-ness (mean over its top 5 concepts of log1p(substantive documents), scaled to 1), with the concepts the citers share, a thin marker (coverage `no-book`) and "maybe in the library" (same title and kind: books have no DOI); `reports` adds `notes/reports/acquisitions.md` (top 200). First run (2026-12-13): 3,854 papers, **3,729 found on Crossref** (125 unknown: arXiv, and DOIs cut by extraction; see findings) in 4 min 50 s (209 requests); a rerun asks nothing. Top 3 *Deep learning* (78 citers), LSTM (77), Random Forests (61); 23 cited from thin topics; 4 maybe in the library (all right, after a fix). `reports` writes both notes in 33 s. `missing` went from 17 s to 1 s (count(*) on the covering index). [design](docs/superpowers/specs/2026-12-13-acquisition-list-design.md) |
| concept trends | `use/trends.py` | **Built and tested** (2026-12-13): `studyapp trends` (read-only, ~10 s) gives each concept's share of the articles with author keywords per half-year (accepted date, else received; from 2023H1, as 95% of articles are from 2025–2026), and rising / falling / new from the last 2 half-years against the 4 before; `reports` adds `notes/reports/trends.md` with a sparkline per concept. First run: 8 half-years (155 → 2,463 articles), 26 rising (graph neural network, attention mechanism, knowledge graph; also the mineral-processing batch), 18 falling (supercapacitor, solar energy), 45 new. Trends in what the owner collects, not necessarily in the field. [design](docs/superpowers/specs/2026-12-13-temporal-views-design.md) |
| reading queue | `use/queue.py` | **Built and tested** (2026-12-13, schema v17): what fills the gaps in what the owner knows. `studyapp queue` (read-only, ~10 s) lists active concepts with keyword demand that the owner hasn't ticked, most demand first, each with its definition, a book (tagged chunks × √(share of the book), so a focused book beats a handbook; the first 40-page stretch nearly as dense as the densest) and an article (a review first). `reports` writes `notes/reports/queue.md` (top 50) and first stores its ticks (`[x]` known, `[-]` not interested) in `concept_knowledge` (owner data); `queue` applies them unstored. Ticks are the owner's choice over read marks on documents (`user_meta` was empty). First run: 2,732 open gaps; top MPC (*A First Course in Predictive Control*, pp. 8–49), PEM fuel cell, machine learning; one acronym mix-up (PCM, see findings). [design](docs/superpowers/specs/2026-12-13-reading-queue-design.md) |
| flashcards | `use/flashcards.py` | **Built and tested** (2026-12-13): `studyapp flashcards` (read-only, ~15 s) writes `data/anki.txt` for Anki's File → Import: one card per active article concept with a definition from the library (manual, or mined ≥ 0.2; Wikipedia-only and undefined concepts skipped by the owner's choice, and the queue's `[-]` ticks), back = definition + where it was mined + the queue's book; one card per acronym. Guids from concept ids, so a re-import updates cards and keeps reviews. First run: **2,142 cards** (1,733 definitions, 409 acronyms). Mined definitions keep PDF line-break hyphens (*tradi-tional*). [design](docs/superpowers/specs/2026-12-13-flashcards-design.md) |
| M5 (lazy re-extraction, ISBN, …) | | Not started |

**Next, in this order** (stages that write can't overlap: the run lock refuses a second one; see Gotchas):
1. Open `../notes` in Obsidian (M4's "done when": concept and book notes render with working links). Search ranking: documents rank by their best chunk; weighting the number of matching chunks would favour handbooks over a passing mention.
2. `define` still rescans every page (16–25 min) whenever the profiles change, i.e. after every `add`. It no longer blocks `tag` (split 2026-12-06), and the pipeline runs it after `tag` and `fts`, so `-define` gives a quicker run. Caching candidates per document wouldn't help much: they depend on the labels, which change whenever `vocab` does.

Code review findings and their fixes: [docs/code-reviews.md](docs/code-reviews.md).

**Findings** (about 20 lessons on the data, DOIs, vocabulary, tagging, ranking and performance) are in [docs/findings.md](docs/findings.md). Read the section for the area you're changing first; add new findings there, not here.

## V2 and V3 were deleted (owner, 2026-12-04)

V4 runs on its own. Everything it needed from them:
- [x] Text extracted from the PDFs themselves, page by page (V2/V3 had lost page breaks).
- [x] Copied into `legacy/` (git-ignored) by a script since removed: `wiki_topics/` (2,025 texts, for M2), the fuel-cell ground-truth TSV (M3), `article_hashes.json`, the V2/V3 compression, rename and batch-move logs, V3's last prompt, and the V2 text of the **45 books with no PDF**.
- [x] Name maps imported into the `file_names` table.
- [x] Tokenizer parity frozen as golden output.
- [x] Books finished with 0 failures; `ingest fallback` done (44 books). V2 and V3 deleted.
- [x] `studyapp import-legacy` (2026-12-05): the compression ledgers (13,994 rows), the 2,025 Wikipedia topics, the 830 labelled fuel-cell books and V3's article names are in the DB (`compression_log`, `wiki_topics`, `fuel_cell_books` (v13), `file_names`). It is the only code that reads `legacy/` (`Paths.legacy_file`); the V2/V3 paths, the bootstrap fallback and `preserve_legacy.py` were removed. **`legacy/` was deleted on 2026-12-05**, after checking that the 44 fallback book texts are in the DB (they exist nowhere else now: back the DB up). `import-legacy` finds nothing to import without it.

## Workflow for new downloads

Drop new PDFs into `../articles/` or `../books/` under their download names. Anything not yet named `<sha256>.pdf` is "incoming".

**Whole pipeline:** `scripts\run_pipeline.bat` runs add articles → add books → vocab → profiles → tag → related → fts → define → export → prompts → stats, each only if switched on (`RUN_` lines at its top, or `+stage`/`-stage` per run, e.g. `-all +fts +export`; `--force STAGE`, `--dry-run`, `--offline`, `--jobs N`, `--log`; `--help` lists all). Every stage is incremental, so an unchanged library passes through in minutes. It skips `add books` with a warning when the book drive is missing, and stops at the first failing stage (exit code 1).

Or stage by stage: `studyapp add articles|books` (dedupe → compress → hash → ingest → enrich → vectors), then `vocab` → `profiles` → `tag` → `related` → `fts` → `define` → `export` → `prompts`. Read-only tools: `query`, `search`, `concept`, `tags`, `cite`, `missing`, `recommend`, `review`, `stats`; owner writes: `meta`, `review accept|reject`.

Every command with its options and examples: [docs/usage.md](docs/usage.md). **Keep it in step with `cli.py`** when adding or changing a command or option (and the README's command table for the common ones).

## Where files live

- Articles: `../articles/<sha256>.pdf` (9,158).
- Book PDFs: normally on the **external drive `D:\`** (9,355 files; `BOOK_ARCHIVE_DIR` in `.env`). `../Move-Pdf.ps1` moves them out of `../books/`, which is usually empty apart from `_original_names.json`. Ingest needs D:\ connected. `source_path` is always stored as `books/<sha>.pdf`, whichever of the two folders holds the file.
- V4 data: `data/studyapp_v4.db` (SQLite, WAL), `data/vectors/` (the index). Both are git-ignored, and the repo has a GitHub remote.
- `examples/PROMPT.txt`: the default input of `studyapp query` (moved from the repo root 2026-12-07).

## Setup and tests

```
conda env create -f env.yml          # env StudyAppV4 (never touch V2/V3's StudyAssistant)
conda activate StudyAppV4
python -m nltk.downloader punkt_tab stopwords
pytest                                # `sources` tests use the real data and skip when it is absent
```

## Conventions

- Checks and reports that must not write open the DB with `db.connect_readonly`.
- `doc_id` = the `<sha256>.pdf` filename stem, which is the hash of the bytes when the file was named. It is never re-keyed when a file is compressed in place. DOI and ISBN are attributes, never keys.
- Document text = pages joined by `\f`; chunk `char_start/char_end` index into `doc_text.text`.
- Schema changes go in a new `SCHEMA_Vn` migration in `db.py` (the DB holds real data). It is at v17.
- Stages whose output refers to chunk ids (`fts`, `tags`) mark each document with `db.chunk_key` (text hash + `ingested_at`): re-extraction renumbers chunks even when the text is unchanged.
- Export notes are matched by the `doc_id` / `concept_id` in their frontmatter, so a renamed note moves with the owner's text.
- A stage fingerprints every input it reads (e.g. `tag`: vocab + vectors fingerprints + a digest of the profiles + its parameters), not only its parent's fingerprint. Files outside the DB that hold concept ids (`data/vectors/concept_profiles.npz`) are checked against `concepts` when loaded.
- Owner data (`tag_review`, a concept's `rejected` status, `manual` definitions) is never rewritten by a rebuild, and is applied when reading, so it takes effect without a rebuild.
- Concept ids are stable across `vocab` rebuilds (an id follows the old concept sharing most labels); an owner's `rejected` status is kept; only `source='article'` concepts are rebuilt. `tag_review` refers to ids, so never renumber concepts. New ids come from `db.new_concept_ids` (a high-water mark in `build_state`), so a deleted concept's id is never reused.
- A stage reads its inputs from the DB, not from folders that can be deleted (`define` reads `wiki_topics`, not `legacy/wiki_topics`), and refuses to rebuild from an empty input that would delete owner-visible rows.
- Per-document derived stages (`enrich`) record the `doc_text` hash they processed in `stage_state`; citations resolve to library documents at query time by `lower(doi)`, so nothing is re-parsed when a cited paper is added.
- Whole-library derived stages (`related`) are rebuilt whole when their fingerprint changes: one document's neighbours depend on every other document. They store only library signals; owner data (ratings, read status) is applied by the reader, so it never needs a rebuild.
- Bump `EXTRACT_VERSION` (`ingest/pdf.py`) or `INDEX_VERSION` (`corpus/vectors.py`) when extraction or weighting changes.
- Only `STUDYAPP_ROOT` in `.env` is absolute. Paths stored in the DB are relative to it.
- No C++: sparse numpy/scipy products replace the old engines.
- Process documents one at a time or in batches; never hold a corpus-wide dense matrix. The index keeps ≤2,000 stems per document.
- Write stages commit per document, holding the write lock only while writing.
- Long writing stages and the ones that move files (`cli.LOCKED_COMMANDS`) take a run lock, `<db>.lock` next to the DB (`studyapp/runlock.py`); the OS drops it when the process ends. Read-only commands and `meta` / `review accept|reject` don't take it, so they work during a run. A new command that writes for minutes or moves files belongs in `LOCKED_COMMANDS`.

## Gotchas

- **Only one writing stage runs at a time.** A second one (another pipeline, or a stage started by hand) exits at once with "another studyapp stage is running (pid …: studyapp …)". Before the lock (2026-12-06), two exports could move the same notes at once and two compress runs could delete each other's temporary files.
- **A PDF that crashes or hangs the extractor fails alone**: reported as failed ("the extractor crashed on this file" / "timed out after 600 s", `PDF_TIMEOUT`) while the rest are extracted. Failures aren't stored, so the file is tried again on every `add` (a hang costs 10 min each time): remove or replace it.
- **Wikipedia failures never stop `define`**: a request that never gets through counts as no page (leads come after the page scan, so an exception there lost it all). Retry-After is capped at 120 s.
- **`run_pipeline.bat` must keep CRLF line endings** (`.gitattributes`): cmd.exe can miss a `:label` in an LF-only batch file. Don't edit it while it's running: cmd reads it as it goes.
- Book extraction on `D:\` takes ~1 s per book with 4 workers; the whole run is a few hours. Rerunning a stopped run resumes it.
