# StudyApp V4

One Python pipeline for ~9,400 books and ~9,200 articles: concepts are learned from article keywords and used to tag book chunks. Design: [ARCHITECTURE.md](ARCHITECTURE.md). Source data, verified facts and gotchas: [HANDOFF.md](HANDOFF.md).

## Status (2026-12-04)

- **M0 scaffold is in place.** Built: package layout, schema (`studyapp/db.py`), tokenizer and phrase normalizer (`studyapp/text.py`), chunker with page spans (`studyapp/corpus/chunk.py`), CLI `studyapp ingest articles|fallback`, `studyapp stats`. All 24 tests pass.
- **PDF extraction is built** (`studyapp/ingest/pdf.py`): page by page, incremental, parallel, in batches committed one at a time (`--batch`). Name maps are copied into the `file_names` table.
- **Articles are done (2026-12-04):** 9,158 extracted, 0 failed, 0 stale filenames; 143,314 pages, 101,922 chunks, all with page spans. 114 articles have no DOI (V3 had 290). 2 were classified as books (no DOI and ≥100 pages).
- **Books are running (started 2026-12-04):** `studyapp ingest books --batch 5 --jobs 2` reads `books/`, then `D:\`. The run is resumable: rerunning the same command skips what is already done. A 10-book trial matched V2's word counts within 0.02%, now with pages, at ~1.5 s per book (~4 h for 9,355).
- **V2/V3 text import** (`studyapp/ingest/bootstrap.py`) is now only the fallback: it never overwrites a document whose text came from its PDF.
- **Not started:** dedupe, compress, prompt query; and M1–M5.
- **Finding for dedupe:** some articles share a DOI with a different PDF (6 among the first 200). V3 keyed the second copy by `sha256:` and lost its DOI; V4 keeps the DOI on both. Same DOI with different bytes probably means the same paper downloaded twice.

## New requirement (owner, 2026-12-04): V2 and V3 will be deleted

`../StudyApp_V2_May18_2024` and `../StudyApp_V3_Dec28_2024` will soon be removed from the local disk. Consequences:

1. **V4 must run on its own.** It reproduces the old workflow end to end:
   `studyapp dedupe → compress → ingest → … → query`
2. **Query output:** every result shows rank, score, a kind tag (`Book` / `Article`), the file name (original title) and the file hash (SHA-256). Ranking follows V2/V3's prompt ranking: prompt stem frequencies, L2-normalized and weighted by TF-IDF, dotted with document weights (V3 `src/cpp/prompt_ranking.cpp`), done in numpy/scipy instead of C++.
3. **Extract text from the PDFs, page by page. V2/V3 text is only a fallback.** Neither V2's `raw_text` nor V3's `article_text` kept page boundaries, and page numbers are needed later (chunk page spans, the page of a mined definition, "where it starts"). Reachable PDFs, checked 2026-12-04: books 9,355/9,400 on `D:\`, articles 9,158/9,158 in `../articles/`. So `ingest` uses PyMuPDF per page (the M5 work, moved forward); bootstrap text is imported only for documents with no PDF or an unreadable one (**45 books**). Those stay page-less.
   - `doc_id` = the PDF's filename stem, not a fresh hash: V2 compressed books in place without renaming them, so their bytes no longer hash to their name.
4. **Copy everything still needed into V4 before the deletion:**
   - [ ] bootstrap the fallback text for the 45 books whose PDF is missing (and any PDF that fails to extract);
   - [ ] V2 `wiki_topics/` (2,025 texts, needed for the M2 Wikipedia fallback);
   - [ ] V2 `prompts/fuel-cell-books-hash-to-title.tsv` (needed for M3 evaluation);
   - [ ] V3 `data/article_hashes.json` (article titles; `books/_original_names.json` is outside V2 and stays);
   - [ ] compression and rename ledgers, so already-compressed PDFs are never compressed a second time (each pass loses image quality): V2 `data/compression_log.csv`, `data/dedupe_log.csv`; V3 `data/article_compression_log.csv`, `data/article_renames.csv`;
   - [ ] freeze the V3-tokenizer parity test as golden output (it loads V3 source and will skip once V3 is gone).
5. **Port, don't import:** V2 `src/modules/dedupe_pdf.py` (tiered: bytes → name → text hash → shingle Jaccard → structural), V2 `src/modules/compress_pdf.py` and V3 `compress_articles.ps1` (Ghostscript, in place, page-count verified, ledger), V3 `src/hash_articles.py` (rename to `<sha256>.pdf`, keep a name manifest).

## Where files live

- Articles: `../articles/<sha256>.pdf` (9,158).
- Book PDFs: normally on the **external drive `D:\`** (9,355 files; `BOOK_ARCHIVE_DIR` in `.env`). `../Move-Pdf.ps1` moves them out of `../books/`, which is usually empty apart from `_original_names.json`. Ingest needs D:\ connected. `source_path` is always stored as `books/<sha>.pdf`, whichever of the two folders holds the file.

## Commands

```
conda env create -f env.yml          # env StudyAppV4 (never touch V2/V3's StudyAssistant)
conda activate StudyAppV4
python -m nltk.downloader punkt_tab stopwords
pytest                                # tests marked `sources` need the real V2/V3 data
studyapp ingest articles [--force] [--jobs N] [--batch N] [--limit N]   # PDFs -> pages, chunks
studyapp ingest books --batch 5 --jobs 2     # books/ then BOOK_ARCHIVE_DIR (D:\); needs the drive
studyapp ingest fallback [--force]    # V2/V3 text, only for documents with no PDF text
studyapp stats
```

## Conventions

- V2/V3 databases are opened read-only (`db.connect_readonly`); V4 never writes to them.
- `doc_id` = the `<sha256>.pdf` filename stem, which is the hash of the bytes when the file was named. It is never re-keyed when a file is compressed in place. DOI and ISBN are attributes, never keys.
- Document text = pages joined by `\f`; chunk `char_start/char_end` index into `doc_text.text`.
- Bump `EXTRACT_VERSION` in `ingest/pdf.py` whenever extraction or cleaning changes.
- Only `STUDYAPP_ROOT` in `.env` is absolute. Paths stored in the DB are relative to it.
- No C++: sparse numpy/scipy products replace the old engines.
- Process documents one at a time or in batches; never hold a corpus-wide dense matrix.
