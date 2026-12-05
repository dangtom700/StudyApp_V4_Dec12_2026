# StudyApp V4

One Python pipeline for ~9,400 books and ~9,200 articles: concepts are learned from article keywords and used to tag book chunks. Design: [ARCHITECTURE.md](ARCHITECTURE.md). Source data, verified facts and gotchas: [HANDOFF.md](HANDOFF.md).

## Status (2026-12-05)

The V2/V3 workflow (dedupe → compress → hash → ingest → query) is **built and tested** (65 tests). It hasn't yet run end to end on the full corpus, because the book extraction is still running.

| Stage | Module | State |
|---|---|---|
| ingest articles | `ingest/pdf.py` | **Done**: 9,158 extracted, 0 failed; 143,314 pages, 101,922 chunks, all with page spans |
| ingest books | `ingest/pdf.py` | **Running** (`--batch 8 --jobs 4`): 4,012/9,355 at 2026-12-05 ~00:10. A 10-book trial matched V2's word counts within 0.02% |
| ingest fallback | `ingest/bootstrap.py` | Built. Run after the books, for the 45 with no PDF (their text is already in `legacy/`) |
| vectors | `corpus/vectors.py` | Built. 1,209 documents tokenized before it was stopped (it was contending with extraction); resumes incrementally |
| query | `use/query.py` | Built. A trial on 1,221 documents gave sensible rankings in 40–110 ms |
| dedupe / sweep | `prep/dedupe.py` | Built and tested. `sweep` (library duplicates, report only) needs the fingerprints, after the books finish |
| compress | `prep/compress.py` | Built. Tested with the real Ghostscript 10.07. Imports the V2/V3 compression logs on first run |
| hash | `prep/hashing.py` | Built and tested |
| M1–M5 (concept vocabulary, tagging, …) | | Not started |

**To do as soon as `ingest books` finishes, in this order** (stages that write must not overlap; see Gotchas):
1. `studyapp ingest fallback`: the 45 books without a PDF.
2. `python scripts/preserve_legacy.py --include-failed`: V2 text for any book whose PDF failed to extract. Then rerun step 1.
3. `studyapp vectors`: tokenizes the rest (~17k documents) and builds the index.
4. `studyapp sweep`: reports library duplicates. Already known: two copies of *Syntax of Dutch*, and articles sharing a DOI.
5. `studyapp query`, to check results on the full corpus.
6. Record the counts here and in HANDOFF.md's M0 checklist.

**Findings:**
- **Articles sharing a DOI:** 6 among the first 200 share a DOI with a different PDF. V3 keyed the second copy by `sha256:` and lost its DOI; V4 keeps it on both. Same DOI with different bytes probably means the same paper downloaded twice.
- **V3's ranking had no effective IDF.** Its idf term was multiplied by a stem's share of the corpus (~1e-5), so it ranked by raw-count cosine. V4 uses sublinear TF-IDF cosine instead.
- **Tokenizer speed:** on punctuation-free text, NLTK `word_tokenize` equals `str.split()` plus 6 Treebank splits (`cannot` → `can not`, …). V4's `tokenize` uses that and is ~45× faster, with identical output. It is checked against the frozen V3 output (`tests/golden/`) and against `tokenize_reference` on real text.

## V2 and V3 will be deleted (owner, 2026-12-04)

V4 must run on its own. Status of everything it needed from them:
- [x] Text extracted from the PDFs themselves, page by page (V2/V3 had lost page breaks).
- [x] Copied into `legacy/` (git-ignored) by `scripts/preserve_legacy.py`: `wiki_topics/` (2,025 texts, for M2), the fuel-cell ground-truth TSV (M3), `article_hashes.json`, the V2/V3 compression, rename and batch-move logs, V3's last prompt, and the V2 text of the **45 books with no PDF**. `config.Paths` falls back to these copies once V2/V3 are gone.
- [x] Name maps imported into the `file_names` table.
- [x] Tokenizer parity frozen as golden output.
- [ ] After the books finish: `preserve_legacy.py --include-failed`, then `ingest fallback`. **After that, V2 and V3 can be deleted.**

## Workflow for new downloads

Drop new PDFs into `../articles/` or `../books/` under their download names. Anything not yet named `<sha256>.pdf` is "incoming". Then run:

```
studyapp add articles|books [--dry-run]     # all five steps below
studyapp dedupe articles|books [--dry-run] [--delete]   # vs. the whole library (DB): sha256 → filename → DOI → text hash → fuzzy
studyapp compress articles|books [--dry-run] [--library] [--preset ebook]   # Ghostscript, verified, never twice
studyapp hash articles|books                # rename to <sha256>.pdf (after compression), record names
studyapp ingest articles|books              # page-by-page extraction
studyapp vectors                            # incremental tokenize + TF-IDF index
studyapp query [PROMPT.txt] [--top N] [--all] [--kind book|article] [--explain]
studyapp sweep                              # library duplicates, report only
studyapp stats
```

`query` prints rank, score, `Book`/`Article`, the file hash (= `<hash>.pdf`) and the original file name.

## Where files live

- Articles: `../articles/<sha256>.pdf` (9,158).
- Book PDFs: normally on the **external drive `D:\`** (9,355 files; `BOOK_ARCHIVE_DIR` in `.env`). `../Move-Pdf.ps1` moves them out of `../books/`, which is usually empty apart from `_original_names.json`. Ingest needs D:\ connected. `source_path` is always stored as `books/<sha>.pdf`, whichever of the two folders holds the file.
- V4 data: `data/studyapp_v4.db` (SQLite, WAL), `data/vectors/` (the index). Copies of V2/V3 files: `legacy/`. Both are git-ignored, and the repo has a GitHub remote.

## Setup and tests

```
conda env create -f env.yml          # env StudyAppV4 (never touch V2/V3's StudyAssistant)
conda activate StudyAppV4
python -m nltk.downloader punkt_tab stopwords
pytest                                # `sources` tests use the real data and skip when it is absent
```

## Conventions

- V2/V3 databases are opened read-only (`db.connect_readonly`); V4 never writes to them.
- `doc_id` = the `<sha256>.pdf` filename stem, which is the hash of the bytes when the file was named. It is never re-keyed when a file is compressed in place. DOI and ISBN are attributes, never keys.
- Document text = pages joined by `\f`; chunk `char_start/char_end` index into `doc_text.text`.
- Schema changes go in a new `SCHEMA_Vn` migration in `db.py` (the DB holds real data). It is at v3.
- Bump `EXTRACT_VERSION` (`ingest/pdf.py`) or `INDEX_VERSION` (`corpus/vectors.py`) when extraction or weighting changes.
- Only `STUDYAPP_ROOT` in `.env` is absolute. Paths stored in the DB are relative to it.
- No C++: sparse numpy/scipy products replace the old engines.
- Process documents one at a time or in batches; never hold a corpus-wide dense matrix. The index keeps ≤2,000 stems per document.
- Write stages commit per document, holding the write lock only while writing.

## Gotchas

- **Don't run two writing stages against the DB at once while an old-code ingest is running.** The book run started before per-document commits existed. It holds the write lock almost continuously, so another writer (including a schema migration on connect) starves and fails with "database is locked". Code written since commits per document, but still prefer running stages one after another.
- Book extraction on `D:\` takes ~1 s per book with 4 workers; the whole run is a few hours. Rerunning a stopped run resumes it.
