# V4 handoff

**Status (2026-12-04):** the design is approved ([ARCHITECTURE.md](ARCHITECTURE.md)) and **M0 is complete** (the whole library extracted page by page, the V2/V3 workflow rebuilt, plus article metadata, citations and a passage locator) and **M1, the concept vocabulary, is built** (116 tests). Live status in CLAUDE.md. **V2 and V3 will be deleted from the local disk soon**: see [CLAUDE.md](CLAUDE.md) for what that requires (a self-contained dedupe → compress → ingest → query workflow, and the files to copy out first). Read ARCHITECTURE.md first; this file covers only what it leaves out: current state, verified facts and things that will catch you out.

## Source data (treat as read-only)

V4 reads from V2 and V3 but never writes to them. Open their databases with `sqlite3.connect("file:<path>?mode=ro", uri=True)`.

| What | Path (relative to `project/`) | Notes |
|---|---|---|
| V2 database | `StudyApp_V2_May18_2024/data/pdf_text.db` | 14 GB. `file_info` has 9,401 rows. `pdf_chunks` holds 1024-word chunks **with 30% overlap**; don't reuse them as V4 chunks |
| V2 extracted text | `StudyApp_V2_May18_2024/data/raw_text/<sha256>.txt` | 9,400 files. **Page breaks lost** (pages joined with `\n`, `src/modules/pdf_to_txt.py:28`) |
| V2 Wikipedia topics | `StudyApp_V2_May18_2024/wiki_topics/<topic>.txt` | 2,025 full article texts, for the fallback vocabulary |
| Book titles | `books/_original_names.json` | `{sha256: [original filenames...]}`. A hash can map to several names; pick the first and strip V2's `_YY_MM_DD_HH_MM_SS` suffix |
| Book PDFs | `books/` | **Currently empty.** PDFs are moved in and out in batches (`StudyApp_V2_May18_2024/data/pdf_batch_state.json`, `pdf_batch_moves.csv`). Bootstrap from `raw_text/` instead |
| V3 database | `StudyApp_V3_Dec28_2024/data/studyapp.db` | 7.6 GB, 9,158 rows. `article_text.full_text` is one string per document, **page breaks lost** |
| Article titles | `StudyApp_V3_Dec28_2024/data/article_hashes.json` | `{sha256: original filename}` |
| Article PDFs | `articles/<sha256>.pdf` | 9,158 files. `articles/note/` holds hand-written Obsidian notes that V3 never reads |
| Book ground truth | `StudyApp_V2_May18_2024/prompts/fuel-cell-books-hash-to-title.tsv` | 830 books with a `category` plus `sha256`, for M3 evaluation. The categories were derived from keyword counts (`fc_signal`), not assigned by hand: trust only `fc_signal` ≥ 2000. Now in `legacy/` |

## Verified facts (checked 2026-12-04, read-only)

- **The tokenizers match.** V3 `src/modules/word_freq.py:24` `tokenize` is a cleaned-up port of V2's `clean_text` (`src/modules/word_freq.py:130`): NLTK Porter stemmer, English stopwords, `isalpha`, repeated-character filter. Port V3's version and add V2's `banned_word` set (line 71).
- **V3 keyword vocabulary.** `article_tags` with `source='intrinsic'` has 29,941 distinct tags. Counting labels longer than 2 characters, support is 4,897 at ≥2 articles, 2,239 at ≥3, 973 at ≥5, 332 at ≥10 and 121 at ≥20. These counts are **before** merging variants.
- **Variant spread, for the M1 acceptance test.** One concept appears as `pem fuel cell` 139, `fuel cell` 112, `proton exchange membrane fuel cell` 107, `pemfc` 96, `pem fuel cells` 39, `proton exchange membrane fuel cells` 23, `polymer electrolyte membrane fuel cell` 21, `proton exchange membrane fuel cell (pemfc)` 17. `fuel cell` should become **broader**, not an alias. Likewise `model predictive control` 396 + `model predictive control (mpc)` 53.

## Gotchas

1. **Re-harvest V3 keywords; don't import `article_tags`.** Its `intrinsic` rows mix three kinds of data under one label:
   - real author keywords;
   - junk single letters (`a` 224, `b` 219, `s` 214… from the spaced-out "a b s t r a c t" header);
   - stemmed fallback words (`energi`, `model`, `system`).

   There's no reliable way to tell them apart afterwards. Run V4's own harvester over `article_text.full_text`, and drop every `expanded` (Datamuse) row.
2. **Some V3 "articles" are books.** File ids starting with `sha256:` have no DOI; the 837-page one is `sha256:c9d158af…`. Classify `kind` by page count, DOI and presence of a Keywords block, not by which corpus a file came from. The same PDF may also be in both corpora, so dedupe by SHA-256.
3. **V2's README describes semantic search that doesn't exist.** No LangChain, Chroma or embedding code; `vector_db/` is empty. Don't plan around it.
4. **V2 `book_catalog` is stale:** 468 rows against 9,401 books. `book_user_meta` is empty, so there's no user data to migrate.
5. **Use a separate environment.** V2 and V3 both use a conda env named `StudyAssistant` (V2 runs Python 3.14, V3 pins 3.12). Give V4 its own env, e.g. `StudyAppV4`, so the old pipelines aren't affected.
6. **Watch memory at scale.** Several hundred thousand book chunks × the stem vocabulary is too large to hold as one matrix. Process per document or in batches of documents, and store only the top-k concepts per chunk.
7. **Windows paths.** Keep paths in `.env` and store them relative to a root, not absolute. V2 and V3 both stored absolute `C:\…` paths in their databases.

## Next step: M0 checklist

- [x] `pyproject.toml` (package `studyapp`, console script `studyapp`), `env.yml` (python 3.12, numpy, scipy, nltk, pymupdf, pytest), `.env.example` with paths to the sources above, `.gitignore` (`data/`, `*.db`, `notes/`).
- [x] `studyapp/db.py`: the schema from ARCHITECTURE.md, plus a `build_state` table (pattern from V3 `src/db.py`). Added `doc_text` (the text chunk offsets point into) and `doc_sources` (V2/V3 provenance); `chunks_fts` deferred to M4.
- [x] `studyapp/text.py`: `tokenize()` (port as described above) and `normalize_phrase()` (lowercase, NFKC, hyphen → space, collapse whitespace).
- [x] `studyapp/ingest/bootstrap.py`:
  - import V2 `raw_text/*.txt` (kind=`book`) and V3 `article_text` (provisional kind from DOI), with titles from both name maps;
  - set `text_status`, and leave `pages` empty;
  - collapse documents with the same SHA-256 into one row.
- [x] `studyapp/corpus/chunk.py`: about 1,000-word chunks, no overlap, with character offsets.
- [x] Tests:
  - the tokenizer matches V3 `tokenize` on a sample text;
  - bootstrap is idempotent (a second run changes nothing);
  - the duplicate check collapses a file that is in both corpora.
- [x] Counts (2026-12-04, all text extracted from the PDFs page by page except 44 V2-fallback books): **9,401 books, 9,156 articles, 18,557 documents**; overlap between the corpora 0; **1,271,321 chunks** (1,252,134 with page spans) over 3,288,761 pages; empty-text documents 0. Library duplicates (`studyapp sweep`): 187 items held more than once, 191 extra copies.

## Code reviews

Findings and their resolutions are logged in [docs/code-reviews.md](docs/code-reviews.md). As of 2026-12-04, 12 findings from two reviews of M2/M3 are all fixed. The two lessons that apply to future stages:
- A stage must fingerprint every input it reads, not only its nearest parent's fingerprint.
- Files outside the DB that hold concept ids (`concept_profiles.npz`) are checked against `concepts` when loaded.

## Open questions (not yet decided)

- Whether to read `articles/note/*.md` (hand-written notes cite PDFs by filename) as extra signal or as a link target in the Obsidian export.
- Open Library ISBN lookup (M5): optional, needs network access.
- ~~Thresholds α, β, τ, k~~: set by the M3 hold-out grid (`Params` in `index/tagger.py`: α 0.5, β 4.0, τ 0.15, k 8). Review bands: each kind's p75–p90 of inferred scores (`index/review.py`, calibrated 2026-12-05).
