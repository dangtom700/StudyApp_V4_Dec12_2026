# Code review log

Findings from code reviews, what each one would have broken, and how it was resolved.
Newest first. Severity: **important** = a bug introduced by the reviewed change;
**pre-existing** = already there; **nit** = minor.

## 2026-12-06: `profiles` / `define` split, sketches with the fingerprints (commit 148d3e7)

Reviewed: commit 148d3e7 (`define` split into `profiles` + `define`, dedupe sketches built in
`update_fingerprints`, row-order-free `profiles.digest`). No bugs found. Checked on the live DB,
read-only, while the pipeline ran:
- **No retag from the new digest formula.** The saved profiles are not in concept-id order, so
  the old and new digests differ (`35e939f8…` vs `4cba8166…`). The per-document `tags`
  fingerprints already carry the new one.
- **The `DEFINITIONS_VERSION` bump costs nothing.** The stored `definitions` fingerprint had an
  old vocab hash, so `define` was due anyway.
- **Short-text documents aren't redone every run.** `pack([])` is `b''`, not NULL, so they leave
  `update_fingerprints`' todo list.
- **`profiles` is dispatched correctly.** `+profiles` and `--force profiles` go through the
  generic `STAGES` loop.

Fixed the same day: #1 and #3. Tests: 191 passed. The pipeline running during the review ran
`define` on the #1 code (profiles current, so the article side was built once, as before):
1,696/2,350 active concepts with a mined definition (72.2%), 77.1% with any.

| # | Severity | Where | Finding | Resolution |
|---|---|---|---|---|
| 1 | nit | `vocab/define.py` | When the profiles were stale, `define` built the article side twice: once in `build_concept_profiles`, then again itself (index, article profiles, topic weights, `match_topics`). That is 3 min 6 s on the library, on every `define` after an `add`. | `_update_profiles` returns the article side it built and `define` reuses it. `labels` is *not* reused: `load_labels` includes the Wikipedia concepts' labels, which the profiles stage has just rewritten, so `define` reads them afterwards. A test counts `build_profiles` calls: one per `define`, profiles current or stale (the old code made two). |
| 2 | nit | `index/tagger.py`, `cmd_tag` | `define` brings stale profiles up to date itself; `tag` refuses with `StaleProfiles`. With `-profiles +tag` after an `add`, the pipeline stops at `tag`. | Open: owner's call (run `profiles` from `cmd_tag`, or keep refusing). |
| 3 | nit | docs, CLI help, `run_pipeline.bat` | `profiles` was described as taking "seconds" (CLAUDE.md: ~1.5 min). Measured on the library: 3 min 6 s. | `~3 min` in `define.py`, `cli.py` and CLAUDE.md, and in `run_pipeline.bat` (lines 8, 31, 302) once the pipeline had finished: it was running during the review, and cmd.exe reads a batch file as it goes, so editing it mid-run can execute garbage. |
| 4 | nit | `cli.py` `_run_dedupe`, `prep/dedupe.py` | `update_fingerprints` runs three times per dedupe (CLI, then dedupe lines 155 and 181). The repeats are cheap (`text_sha256` comes before `text` in `doc_text`). Separately, dedupe's docstring says "dry_run changes nothing", but fingerprints (a cache) are written in a dry run; that was already so. | Left as is. |
| 5 | nit | `tests/test_cli.py` | No test covers `cmd_profiles` or `_m2_inputs`' "no concepts yet" path. | Open. |

**Lesson:** a hash formula whose output is stored (here in 18k `stage_state` rows) changes like
a schema: check the stored values before assuming the change is free. And when reusing a
computation across a write, check which of its inputs that write touches.

## 2026-12-05 (2): M0/M1 layer and legacy dependencies, before the legacy cleanup

Reviewed for the first time: config, ingest (pdf, bootstrap, names, article_meta), prep (dedupe,
compress, hashing, fingerprint), corpus (vectors, citations, chunk), query, passages, M1 vocab,
CLI; everything reading `legacy/` first. Findings 1–4 and suggestion 1 were fixed the same day,
then `studyapp import-legacy` ran on the live DB. Tests: 192 passed. Schema v12.

| # | Severity | Where | Finding | Resolution |
|---|---|---|---|---|
| 1 | important | `vocab/define.py` | `define` re-read `legacy/wiki_topics` on every run; with the folder gone it loaded no topics and deleted every Wikipedia concept: 1,961 concepts, 57,762 document and 817,783 chunk tags. The fingerprint didn't cover the topics, so this would have happened silently on the next `define` after any `add`. | Topics live in the `wiki_topics` table (v12), imported once from the folder (additively). Their digest is part of the fingerprint; `adopt_topics` updated the stored one, since the last run read the same files (no 25 min rerun). With no topics while Wikipedia concepts exist, `define` refuses (`NoTopics`). |
| 2 | pre-existing | `prep/compress.py` | The V2/V3 compression ledgers were imported only inside `compress`, which had never run under V4: `compression_log` was empty. Deleting `legacy/ledgers` would have let `compress --library` compress ~4,800 books and 9,158 articles a second time (permanent image loss). | `studyapp import-legacy` imported 13,994 rows. A dry run now skips all 9,158 articles and 4,248 books. |
| 3 | pre-existing | `vocab/build.py`, `vocab/define.py` | New concept ids were `max(concept_id) + 1`, so a deleted top id was handed out again. `tag_review` has no FK, and vault notes follow `concept_id`: verdicts and the owner's notes would attach to a different concept. Wikipedia concepts hold the top 1,966 ids, so finding 1 would have freed them all. | `db.new_concept_ids`: a high-water mark in `build_state` (`concept_id_high`, set to 29,266 by v12). |
| 4 | important | `ingest/article_meta.py` | The last year fallback read `documents.title`, which became the full title (`studyapp titles`). A re-parse would have dropped the year of 114 articles and changed one to a year in its title ("…GLOBOCAN 2022"). | The year comes from the download name (`file_names`). Re-parse check on real data: 0 lost, 0 changed. |
| S1 | nit | `corpus/vectors.py`, `use/query.py` | The index files were written in place, before the matrix's atomic replace: an interruption left new stems/doc ids next to the old matrix, and `load_index` would attribute scores to the wrong documents. | All files go to temporary names, then are swapped in while a `.building` marker exists. `load_index` (and `tag`) refuse the directory while it exists, and check that the shapes agree. |

**Found while verifying #2, fixed the same day:** 236 books whose last log entry is `compressed`
were smaller than the logged output (compressed again after V2 logged them). The skip rule
needed an exact size match, so `compress --library` would have compressed them once more. Now a
hash-named file with any `compressed` entry under its name is skipped (its name is its doc_id);
incoming download names, which can recur, keep the size rule. Dry run: 4,484 books skipped
(+236), 4,905 to process.

**Legacy cleanup, the same day:** the fuel-cell TSV went into `fuel_cell_books` (schema v13, 830
rows; `eval --books` unchanged, 26/31 in the strong tier) and V3's article names into
`file_names`, both through `import-legacy`, now the only reader of `legacy/`. Removed: the V2/V3
paths in `config`, `ingest/bootstrap.py`, `scripts/preserve_legacy.py`, the V3-id DOI fallback
in `identity`, the V3 tokenizer parity test (the frozen `tests/golden/` output stays). Tests: 189.

**Lesson:** before deleting a folder, find every reader of it, including stages that rebuild
rows *from* it: an absent input looks exactly like "everything was removed".

## 2026-12-05: M4 search, concept pages, recommendations, Obsidian export; article titles

Reviewed: commit 5890f43 (M4) plus the uncommitted changes (FTS search filters, full article titles,
CLI). Findings 1–3 and suggestions 1–4 were fixed the same day. Tests: 187 passed. Schema v11.

| # | Severity | Where | Finding | Resolution |
|---|---|---|---|---|
| 1 | important | `corpus/fts.py` `build_fts` | The marker was the text hash only. Re-extraction rewrites a document's chunks under new ids even when its text is unchanged, so `fts` purged the old rows and then skipped the document as unchanged. It stayed unsearchable for good (reproduced: `unchanged=1, purged=1`, 0 rows). | The marker is `db.chunk_key` (text hash `@` `ingested_at`, which ingest stamps whenever it rechunks) plus `FTS_VERSION`. Migration v11 stamps existing markers (nothing had been re-extracted since `fts` ran): all 18,557 stay current. |
| 2 | pre-existing | `index/tagger.py` `tag_library` | Same cause: re-extraction cascade-deletes `chunk_concepts` with the old chunks, and the document was skipped as unchanged, keeping its document tags but losing every chunk tag ("where it starts", facets, `--concept`). | Marker `chunk_key/fingerprint`; covered by v11 too. |
| 3 | important | `use/export_obsidian.py` | Notes were found by file name only. A title change (a fuller article title, a concept's new spelling) wrote a new note and left the owner's text in a stale one. A change of case only kept the old case on disk (case-insensitive file system), so links using the new case broke on GitHub and Linux. | `_follow_renames`: before writing, each note is found by the `doc_id` / `concept_id` in its frontmatter and moved to its new name (compared exactly, so case counts). Two phases through a temporary name, so swaps and case-only renames work on Windows. A target held by an owner's file, or by another note with owner text, is never overwritten. `ExportResult.renamed`. Live vault: 0 to move. |
| S1 | nit | `use/search.py` | `--concept` filtered after the 3,000-chunk cap, so a common word could return nothing for a concept that has matches. | A `JOIN chunk_concepts` in the SQL, like `--kind` and `--year`. |
| S2 | nit | `cli.py` `search` | Per-document match counts were lower bounds when the cap was hit, with no sign of it. | Shown as `N+` when capped. |
| S3 | nit | `ingest/titles.py` `fill_article_titles` | With `--force`, an article whose PDF wasn't found (moved, another machine) was treated as having no metadata: its full title went back to the cut download name. | Skipped and counted (`missing_pdf`), title and marker untouched. |
| S4 | nit | `use/export_obsidian.py`, `cli.py` | Book PDF links always pointed at the archive drive, also for books still in `../books` waiting for `Move-Pdf.ps1`. | `pdf_dirs` takes folders in order; the link goes to the one holding the file, else the last (the drive, when disconnected). |

**Lesson:** an incremental marker must cover everything the stage's output points at, not
just the text it read. Chunk ids are such an input: a rebuild upstream that keeps the text
but renumbers rows invalidates every row-keyed derivative.

## 2026-12-04 (2): M3 tagger, rollup, review queue; M2 rerun changes

Reviewed: `studyapp/index/` (tagger, rollup, evaluate, review), the `define` and `vocab`
changes for the second M2 run, CLI. All 8 fixed the same day; tests 155 passed.

| # | Severity | Where | Finding | Resolution |
|---|---|---|---|---|
| 1 | important | `index/tagger.py` `tag_library` | The tagging fingerprint covered only `define`'s fingerprint, and the saved `concept_profiles.npz` wasn't checked against the current concepts. After `studyapp vocab` (but before `define`): already tagged documents were skipped as unchanged with the old lexicon, and `--force` inserted deleted concept ids → `IntegrityError` partway through. | The fingerprint now covers exactly what the tagger reads: the vocab and vectors fingerprints, a content digest of the profiles (`profiles.digest`), and the parameters. Re-mining definitions alone no longer retags. `tag` refuses to run (`StaleProfiles`) when `define` predates the vocabulary or index (`define.profiles_current`). |
| 2 | important | `index/tagger.py`, `index/review.py` | A Wikipedia concept the owner set to `rejected` kept its profile row, so it was still tagged and shown by `studyapp tags`. | Profile rows are restricted to active concepts when loaded (`profiles.restrict`), as are the Wikipedia set and the broader links. `tags_of` hides non-active concepts immediately, before any retag. |
| 3 | important | `index/tagger.py` `Lexicon.count` | The "written as an acronym" check needed ≥2 capitals, so `H2`, `3D`, `5G` never counted as label hits. | `_as_acronym`: every letter a capital, with a plural `s` allowed (`PEMFCs`). |
| 4 | pre-existing | `vocab/define.py` | The `definitions` fingerprint was committed before `concept_profiles.npz` was written, so an interrupted run could be remembered as done with stale profiles on disk. | Profiles are saved first, then the fingerprint is recorded. |
| 5 | nit | `index/tagger.py` `signals` | Each chunk's signals were cut to 40 using the *default* α/β, so the evaluation grid's other α values never saw candidates they would rank higher. | Pruning no longer depends on the parameters: every label hit is kept, then the closest profiles fill the rest. |
| 6 | nit | `index/rollup.py` | A broader concept tagged only by inheritance copied its narrower concept's coverage and chunk count, so `studyapp tags` showed "40% of chunks" for a concept no chunk carried. | Inherited-only tags have coverage `NULL` and 0 chunks, and are shown as "via narrower". "Where it starts" is kept. |
| 7 | nit | `vocab/definitions.py` | The equation filter covered the whole math-operators block, so prose like "below −5 °C … −30 °C" (U+2212) was rejected as an equation. | Only math italics and the Hangul syllables that broken PDF fonts map them to. `DEFINITIONS_VERSION` 3. |
| 8 | nit | `index/tagger.py` `scan` | Every batch was submitted at once; if the writer fell behind, finished signals for up to 1.27 M chunks could pile up in memory. | A bounded window: 4 batches per worker in flight. |

**Lesson:** a stage whose inputs come from several upstream stages must fingerprint
each input it reads, not just its nearest parent. Artifacts outside the database
(`concept_profiles.npz`) that refer to ids inside it are checked against the
database when loaded.

## 2026-12-04 (1): M2 definition scan (`vocab/definitions.py` `scan_library`)

Reviewed at medium effort after progress reporting was switched to `as_completed`. All 4 fixed.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | important | With more than one worker, results arrived in completion order. Scoring cuts tied candidates at 200 per concept with a stable sort, so mined definitions could differ between two runs on the same data. | Results are collected as they finish (for progress) and joined in submission order. A test compares `jobs=1` with `jobs=2`. |
| 2 | important | Same cause: article candidates (documents are ordered articles first) no longer won ties against books. | Fixed by #1. |
| 3 | pre-existing | On a failed batch or Ctrl-C, the error surfaced only after every queued batch had run. | `shutdown(cancel_futures=True)` before re-raising. |
| 4 | pre-existing | `jobs=1` left a read connection to the DB open. | Closed in `finally`. |

**Related finding the same day (not from the review):** a regex in `clean_page_text` with
nested repetition (`(?:Author year;)+`) backtracked exponentially on long author-year
citation lists in books. It took 1.1 s on a 2,000-character page, and a full-library
scan hung. Rewritten without nesting (<1 ms); a regression test keeps dense citation
pages under 0.5 s.
