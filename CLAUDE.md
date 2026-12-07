# StudyApp V4

One Python pipeline for ~9,400 books and ~9,200 articles: concepts are learned from article keywords and used to tag book chunks. Design: [ARCHITECTURE.md](ARCHITECTURE.md). Source data, verified facts and gotchas: [HANDOFF.md](HANDOFF.md).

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
| M5 (lazy re-extraction, ISBN, …) | | Not started |

**Next, in this order** (stages that write can't overlap: the run lock refuses a second one; see Gotchas):
1. Open `../notes` in Obsidian (M4's "done when": concept and book notes render with working links). Search ranking: documents rank by their best chunk; weighting the number of matching chunks would favour handbooks over a passing mention.
2. `define` still rescans every page (16–25 min) whenever the profiles change, i.e. after every `add`. It no longer blocks `tag` (split 2026-12-06), and the pipeline runs it after `tag` and `fts`, so `-define` gives a quicker run. Caching candidates per document wouldn't help much: they depend on the labels, which change whenever `vocab` does.

Code review findings and their fixes: [docs/code-reviews.md](docs/code-reviews.md).

**Findings:**
- **Articles sharing a DOI:** 6 among the first 200 share a DOI with a different PDF. V3 keyed the second copy by `sha256:` and lost its DOI; V4 keeps it on both. Same DOI with different bytes probably means the same paper downloaded twice.
- **V3's ranking had no effective IDF.** Its idf term was multiplied by a stem's share of the corpus (~1e-5), so it ranked by raw-count cosine. V4 uses sublinear TF-IDF cosine instead.
- **Citation DOIs wrap across lines** in PDF text. Rejoining them is needed, but only where the continuation can be part of a DOI: after a trailing `.`, a capital letter is the next reference's author (`…114274.` ⏎ `Huang, X.`). That was ~40% of naive joins and would have destroyed those citations.
- **Reference lists win naive passage search** (they are dense with the query's terms). A chunk with ≥30 citation markers per 1,000 words is treated as references: ~99% caught, ~2.5% of body chunks flagged (400-article sample).
- **Book typesetting breaks DOIs:** U+2010 hyphens serve both as real DOI hyphens (`978‐1‐4939…`) and as line-break hyphens (`j.heli‐` ⏎ `yon`); after a letter it's treated as a break. A DOI suffix with no digit is a stub (all 352 such DOIs with ≥3 citers were). `CITATIONS_VERSION` 3.
- **Zero-width spaces inside DOIs** (U+200B, inserted by some book publishers for line breaking) broke 65k of the 918k citations from 746 documents; regex `\s` doesn't match them. Citations strip them first (`CITATIONS_VERSION` 2). Inside words they are negligible (0.001%), so text wasn't re-extracted.
- **A correlated `NOT EXISTS … lower(doi)` was planned as a full index scan per row**: minutes at 918k citations. `missing` uses `NOT IN (SELECT lower(doi) …)` (5.7 s). Check `EXPLAIN QUERY PLAN` for `SCAN` inside correlated subqueries on big tables.
- **Acronyms in clustering:** an acronym joins only its *dominant* expansion in the text (`soc` → state of charge 349, not solid oxide cell 11), and two expansions of one acronym merge only with the same initials **and** head word (proton exchange / polymer electrolyte membrane fuel cell). An expansion needs evidence in the text: "PEM fuel cell" joins PEMFC only because articles define `PEM`.
- **Tokenizer speed:** on punctuation-free text, NLTK `word_tokenize` equals `str.split()` plus 6 Treebank splits (`cannot` → `can not`, …). V4's `tokenize` uses that and is ~45× faster, with identical output. It is checked against the frozen V3 output (`tests/golden/`) and against `tokenize_reference` on real text.
- **Books supply most definitions:** 1,280 of the first run's 1,625 mined primary definitions came from books (textbooks define; papers mostly don't). On articles alone, coverage was 40%.
- **Definition sentences need shape filters, not just patterns:** "X are W…" is mostly passives ("are fitted using…") unless W is a noun with a class clause ("…devices that…"); "The X is…" is usually the paper's own object. Evaluative openers ("a promising approach", "the most used") are scored down. A weak best sentence (score <0.2) yields to a relevant Wikipedia lead as the primary definition, without dropping it.
- **Regex catastrophic backtracking on book pages:** a citation pattern with nested repetition (`(?:Author year;)+`) took >1 s per page on long author-year lists and hung the full scan. Patterns run over book text need no nested quantifiers; a test keeps dense citation pages under 0.5 s.
- **Wikipedia titles:** normalized labels lose hyphens and capitals ("condition based maintenance" finds no page); the authors' commonest spelling is tried first. A redirect can change the subject ("sliding mode observer" → *Sliding mode control*): accepted only if every stem of the label is in the extract.
- **Generic one-word concepts dominate naive tagging:** *control* was wrong in the top 5 of 407 hidden articles and right in 5. One-word, non-acronym labels give no label hits (they're tagged by profile only), and documents rank tags by score × a concept-IDF weight (`concept_stats`): P@5 0.200 → 0.248, R@10 0.591 → 0.655.
- **V2's fuel-cell book labels are keyword counts, not judgements:** its weak-signal "fuel-cell" books include petroleum, heavy-metal and power-engineering handbooks. `eval --books` reports recall per V2 `fc_signal` tier (≥2000: 84% in the top 10; <1000: 29%); only the strong tier is a real test.
- **Books and articles score on different scales:** median inferred-tag score 0.60 for books vs 1.40 for articles (books' coverage fractions are smaller), so thresholds on raw scores need one value per kind (`REVIEW_BANDS`: each kind's p75–p90). Agreement with author keywords rises steadily with the score, with no knee to cut at.
- **Dedupe's fuzzy tier compares a long download with thousands of books:** its ±2% length band is on canonical text cut at 20,000 words, which every book reaches. Library sketches built on first use made the first `add` after the library build run for tens of minutes; `update_fingerprints` now builds the sketch with the text hash (a one-time backfill of rows without one, with progress, at the start of dedupe).
- **A content digest must not depend on row order:** the tag fingerprint hashed the profile matrix row by row. When the topics moved from files (`sorted(glob)`, case-insensitive on Windows) to `wiki_topics` (`ORDER BY title`), identical profiles got a new digest and would have retagged the library (~21 min) for nothing. `profiles.digest` now sorts rows by concept id.
- **Live recommendations didn't scale:** scoring one seed against the library cost ~0.4 s (the text product alone 0.2 s, the concept SQL 0.17 s), so `export --related 10` took ~3 h per run and nothing was reused. In blocks of 500 seeds the same products cost ~10 ms per document. Hence `related` stores candidates and `recommend` reads them. With the 0.25 floor, a citation alone (0.15) no longer makes a candidate; a pair also needs shared text or concepts.
- **Long prompts break plain TF-IDF ranking:** over a 100–1,400-term prompt, a few rare words carry the score (the resume prompt's top book matched on *gitignore, github*; the wind-turbine prompt's on *superalloy*). Damping the prompt's term weights, scoring section coverage and the document's title fixed those. The title signal mattered most in the grid: V2's top books for a topic are mostly ones whose title names it. The curated lists are a biased test set (picked from V2/V3's top ~100), so ticks in the vault are the real one.
- **The article hold-out must drop page 1:** it prints the keywords being predicted. Chunks starting on page 1 are excluded, which also matches how books are tagged.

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

Or stage by stage:

```
studyapp add articles|books [--dry-run]     # dedupe → compress → hash → ingest → enrich → vectors
studyapp dedupe articles|books [--dry-run]  # vs. the whole library (DB): sha256 → filename → DOI → text hash → fuzzy; duplicates are deleted
studyapp compress articles|books [--dry-run] [--library] [--preset ebook]   # Ghostscript, verified, never twice
studyapp hash articles|books                # rename to <sha256>.pdf (after compression), record names
studyapp ingest articles|books              # page-by-page extraction
studyapp enrich [--force]                   # article metadata (journal, year, dates, abstract, keywords) + cited DOIs
studyapp vectors                            # incremental tokenize + TF-IDF index
studyapp query [PROMPT.txt] [--top N] [--all] [--kind book|article] [--explain]
               [--year-from Y] [--year-to Y] [--journal TEXT] [--no-passages]
studyapp cite <hash|prefix|DOI>             # what it cites / what cites it, within the library
studyapp missing [--min 5] [--top 50] [--csv FILE]   # most-cited papers you don't have (offline labels)
studyapp sweep                              # library duplicates, report only
studyapp titles [--dry-run] [--force]       # titles from the PDF: full article titles (cut download names), documents with no name
studyapp vocab [--force]                    # M1: concepts from article keywords (after enrich)
studyapp profiles [--force]                 # M2: concept profiles + Wikipedia concepts (after vocab, ~3 min; what tag needs)
studyapp define [--force] [--offline]       # M2: mined definitions, Wikipedia fallback (~25 min; runs profiles first)
studyapp concept <label|acronym>            # a concept's definitions, labels, broader/narrower/related, top books and articles
studyapp tag [--force]                      # M3: concept tags per chunk and per document (after profiles, ~21 min)
studyapp related [--force]                  # M4: store every document's recommendation candidates (after tag, ~5 min)
studyapp eval [--grid] | --books            # M3: article hold-out P@5/R@10, or V2's fuel-cell book check
studyapp tags <hash|prefix|DOI>             # a document's tags, where each starts
studyapp review [accept|reject <hash> <concept>]   # doubtful tags; verdicts survive every rebuild
studyapp fts [--force]                      # M4: full-text index over chunk text (incremental)
studyapp search WORDS... [--concept C] [--kind K] [--year-from Y] [--year-to Y] [--top N]   # exact words/"phrases"/FTS5 syntax
studyapp recommend <hash|prefix|DOI> [--top N] [--kind K] [--include-read]   # what to read next, with reasons (reads `related`)
studyapp meta <hash|prefix|DOI> [--status unread|reading|read] [--rating 1-5] [--note TEXT]   # owner data, never rebuilt
studyapp export [--out DIR] [--no-articles] [--related N] [--prune]   # Obsidian vault (default <STUDYAPP_ROOT>/notes)
studyapp prompts [--vault DIR] [--top 30]    # a reading list per prompt note in <vault>/prompts; reads your ticks back first
studyapp prompts --eval [--grid]             # the prompt ranking vs V2/V3 on your judgements (read-only); --grid searches its weights
studyapp prompts --import-baseline DIR | --import-list PROMPT FILE   # V2/V3 results; a curated list as judgements (done)
studyapp import-legacy                      # legacy/ -> DB: ledgers, Wikipedia topics, fuel-cell labels, article names (done; folder deleted)
studyapp stats
```

`query` prints rank, score, `Book`/`Article`, the file hash (= `<hash>.pdf`) and the original file name; then journal · year · cited-by count (after `enrich`) and the best page with a snippet. Year/journal filters drop documents without article metadata (books).

## Where files live

- Articles: `../articles/<sha256>.pdf` (9,158).
- Book PDFs: normally on the **external drive `D:\`** (9,355 files; `BOOK_ARCHIVE_DIR` in `.env`). `../Move-Pdf.ps1` moves them out of `../books/`, which is usually empty apart from `_original_names.json`. Ingest needs D:\ connected. `source_path` is always stored as `books/<sha>.pdf`, whichever of the two folders holds the file.
- V4 data: `data/studyapp_v4.db` (SQLite, WAL), `data/vectors/` (the index). Both are git-ignored, and the repo has a GitHub remote.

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
- Schema changes go in a new `SCHEMA_Vn` migration in `db.py` (the DB holds real data). It is at v15.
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
