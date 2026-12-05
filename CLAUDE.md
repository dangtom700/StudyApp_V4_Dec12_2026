# StudyApp V4

One Python pipeline for ~9,400 books and ~9,200 articles: concepts are learned from article keywords and used to tag book chunks. Design: [ARCHITECTURE.md](ARCHITECTURE.md). Source data, verified facts and gotchas: [HANDOFF.md](HANDOFF.md).

## Status (2026-12-04)

The V2/V3 workflow (dedupe → compress → hash → ingest → query) is **built and tested**, plus three features V2/V3 never had: article metadata, a citation graph, and a passage locator (98 tests). It hasn't yet run end to end on the full corpus, because the book extraction is still running.

| Stage | Module | State |
|---|---|---|
| ingest articles | `ingest/pdf.py` | **Done**: 9,158 extracted, 0 failed; 143,314 pages, 101,922 chunks, all with page spans |
| ingest books | `ingest/pdf.py` | **Done** (2026-12-04): 9,355 extracted, 0 failed. Library: 18,557 documents, 3.29 M pages, 1.27 M chunks |
| ingest fallback | `ingest/bootstrap.py` | **Done**: 44 inserted from V2 text (the 45th had PDF text). These 44 have no pages |
| titles | `ingest/titles.py` | **Done**: 331 books had no download name; 324 titled from PDF metadata, 7 from the first page (`derived_titles`) |
| vectors | `corpus/vectors.py` | **Done**: 18,557 documents × 1.0 M stems, 31.2 M nonzeros |
| query | `use/query.py` | Built. A trial on 1,221 documents gave sensible rankings in 40–110 ms |
| dedupe / sweep | `prep/dedupe.py` | Built and tested. `sweep` (library duplicates, report only) needs the fingerprints, after the books finish |
| compress | `prep/compress.py` | Built. Tested with the real Ghostscript 10.07. Imports the V2/V3 compression logs on first run |
| hash | `prep/hashing.py` | Built and tested |
| enrich: metadata | `ingest/article_meta.py` | Built and tested. Read-only trial on 9,156 articles: journal 95%, year 99.9%, abstract 97%, keywords 97.5% (median 5; 29k distinct, 2.2k in ≥3 articles) |
| enrich: citations | `corpus/citations.py` | Built and tested. Trial on the articles: 192k citations, **1,175 in-library links**, **837 missing papers cited by ≥5** of yours |
| passages | `use/passages.py` | Built and tested. Best page + snippet per hit, ~20 ms per document; skips reference lists and the title block |
| M1–M5 (concept vocabulary, tagging, …) | | Not started |

**To do as soon as `ingest books` finishes, in this order** (stages that write must not overlap; see Gotchas):
1. ~~`studyapp ingest fallback`~~ done. ~~`preserve_legacy.py --include-failed`~~ not needed (no book failed). ~~`studyapp vectors`~~ done. ~~`studyapp titles`~~ done.
4. `studyapp sweep`: reports library duplicates. Already known: two copies of *Syntax of Dutch*, and articles sharing a DOI.
5. `studyapp enrich`: article metadata and citations.
6. `studyapp query --explain`, `studyapp missing`, `studyapp cite <hash>`, to check results on the full corpus.
7. Record the counts here and in HANDOFF.md's M0 checklist.

**Findings:**
- **Articles sharing a DOI:** 6 among the first 200 share a DOI with a different PDF. V3 keyed the second copy by `sha256:` and lost its DOI; V4 keeps it on both. Same DOI with different bytes probably means the same paper downloaded twice.
- **V3's ranking had no effective IDF.** Its idf term was multiplied by a stem's share of the corpus (~1e-5), so it ranked by raw-count cosine. V4 uses sublinear TF-IDF cosine instead.
- **Citation DOIs wrap across lines** in PDF text. Rejoining them is needed, but only where the continuation can be part of a DOI: after a trailing `.`, a capital letter is the next reference's author (`…114274.` ⏎ `Huang, X.`). That was ~40% of naive joins and would have destroyed those citations.
- **Reference lists win naive passage search** (they are dense with the query's terms). A chunk with ≥30 citation markers per 1,000 words is treated as references: ~99% caught, ~2.5% of body chunks flagged (400-article sample).
- **Tokenizer speed:** on punctuation-free text, NLTK `word_tokenize` equals `str.split()` plus 6 Treebank splits (`cannot` → `can not`, …). V4's `tokenize` uses that and is ~45× faster, with identical output. It is checked against the frozen V3 output (`tests/golden/`) and against `tokenize_reference` on real text.

## V2 and V3 will be deleted (owner, 2026-12-04)

V4 must run on its own. Status of everything it needed from them:
- [x] Text extracted from the PDFs themselves, page by page (V2/V3 had lost page breaks).
- [x] Copied into `legacy/` (git-ignored) by `scripts/preserve_legacy.py`: `wiki_topics/` (2,025 texts, for M2), the fuel-cell ground-truth TSV (M3), `article_hashes.json`, the V2/V3 compression, rename and batch-move logs, V3's last prompt, and the V2 text of the **45 books with no PDF**. `config.Paths` falls back to these copies once V2/V3 are gone.
- [x] Name maps imported into the `file_names` table.
- [x] Tokenizer parity frozen as golden output.
- [x] Books finished with 0 failures; `ingest fallback` done. **V2 and V3 can now be deleted.**

## Workflow for new downloads

Drop new PDFs into `../articles/` or `../books/` under their download names. Anything not yet named `<sha256>.pdf` is "incoming". Then run:

```
studyapp add articles|books [--dry-run]     # dedupe → compress → hash → ingest → enrich → vectors
studyapp dedupe articles|books [--dry-run] [--delete]   # vs. the whole library (DB): sha256 → filename → DOI → text hash → fuzzy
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
studyapp titles [--dry-run]                 # title documents with no download name from the PDF itself
studyapp stats
```

`query` prints rank, score, `Book`/`Article`, the file hash (= `<hash>.pdf`) and the original file name; then journal · year · cited-by count (after `enrich`) and the best page with a snippet. Year/journal filters drop documents without article metadata (books).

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
- Schema changes go in a new `SCHEMA_Vn` migration in `db.py` (the DB holds real data). It is at v5.
- Per-document derived stages (`enrich`) record the `doc_text` hash they processed in `stage_state`; citations resolve to library documents at query time by `lower(doi)`, so nothing is re-parsed when a cited paper is added.
- Bump `EXTRACT_VERSION` (`ingest/pdf.py`) or `INDEX_VERSION` (`corpus/vectors.py`) when extraction or weighting changes.
- Only `STUDYAPP_ROOT` in `.env` is absolute. Paths stored in the DB are relative to it.
- No C++: sparse numpy/scipy products replace the old engines.
- Process documents one at a time or in batches; never hold a corpus-wide dense matrix. The index keeps ≤2,000 stems per document.
- Write stages commit per document, holding the write lock only while writing.

## Gotchas

- **Don't run two writing stages against the DB at once while an old-code ingest is running.** The book run started before per-document commits existed. It holds the write lock almost continuously, so another writer (including a schema migration on connect) starves and fails with "database is locked". Code written since commits per document, but still prefer running stages one after another.
- Book extraction on `D:\` takes ~1 s per book with 4 workers; the whole run is a few hours. Rerunning a stopped run resumes it.
