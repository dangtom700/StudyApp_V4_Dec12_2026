# Learned DOIs: Crossref title match and `meta --doi`

Follows the [acquisition list](2026-12-13-acquisition-list-design.md). Branch `feature/learned-doi`.

## Why

The owner downloaded papers from `notes/reports/acquisitions.md`, ran the pipeline, and several stayed on the
list. `missing()` (corpus/citations.py) drops a cited paper only when a library document has its DOI in
`documents.doi`, and ingest takes that DOI from **page 1's text only** (ingest/pdf.py, `find_article_doi`).
Investigation on 2026-12-14 (580 articles, 221 books added):

| Downloaded | DOI at ingest | On the list after the run |
|---|---|---|
| *Deep learning* (LeCun, was #1), XGBoost, LIME, several Elsevier papers | page 1 | gone |
| *Random Forests* (Kluwer 2001), *Differential Evolution* (Kluwer 1997) | none: no DOI printed anywhere (assigned later) | still listed |
| *Production, use, and fate of all plastics ever made* (Science Advances) | none: the DOI is on pages 5–6 | still listed, and counted **itself** as a citer (37) |
| *Attention Is All You Need* (arXiv) | none, and Crossref has no record of `10.48550/arxiv.1706.03762` | still listed |

The library has 125 articles with no DOI. The classic, most-cited papers are the ones least likely to print a
DOI, so the list fails on the papers at its top.

**Goal:** a paper the owner downloads leaves the acquisition list on the next run, and links up as a library
document everywhere a DOI is used (`cite`, `related`, export, dossier, dedupe).

## Decisions (owner, 2026-12-14)

- Two sources of a DOI besides page 1: **a Crossref title match** against the records `studyapp crossref`
  already cached, and **a DOI the owner sets by hand** (`studyapp meta <doc> --doi …`).
- **Matches are applied automatically**, not ticked, and listed under **"DOIs learned"** in
  `acquisitions.md` so the owner can check them. A wrong one is undone with `meta --doi none`.

## Goals, non-goals, anti-goals

- **Goals:** the three matchable downloads above get their DOI with no action from the owner; *Attention* gets
  its DOI with one command; every learned or owner-set DOI survives re-extraction.
- **Non-goals:**
  - matching **books** automatically (see the trial below: the rule gives wrong DOIs on books);
  - looking up DOI-less documents that aren't on the list (Crossref's bibliographic search);
  - finding the DOI on later pages (a new `EXTRACT_VERSION` and a library-wide re-extraction);
  - removing the `held` ("maybe in the library") marker: it still covers books and unmatched articles.
- **Anti-goals:**
  - a wrong DOI applied quietly, which drops a paper the owner doesn't have and links unrelated documents;
  - a rebuild, re-extraction or matcher run that changes a DOI the owner set;
  - any extra online request.

## Approaches

**Where the DOI comes from** (owner chose 1 + 2 out of four):
1. *Chosen:* match DOI-less articles against the **cached Crossref records** of missing papers. It's local and
   cheap, and it only knows the papers on the list, which is exactly the papers that matter here.
2. *Chosen:* the owner sets the DOI by hand. It's the only way for papers Crossref doesn't know (arXiv) and for books.
3. *Not chosen:* search for the DOI beyond page 1 (repeats in page headers and footers). Fixes Plastics only
   and needs a library-wide re-extraction.
4. *Not chosen:* treat a `held` title match as held. Changes only the report; nothing links up.

**Where the DOI is stored** (my call):
- *Chosen:* the source of truth is a new table `doc_doi`, and the result is **copied into `documents.doi`**.
  The nine readers of `documents.doi` (dedupe, `sweep`, `cite`/`cited_by`, `missing`, `related`, export,
  dossier, `meta`'s DOI lookup, `stats`) work without any change. Ingest copies the DOI back after a
  re-extraction, since `_write` overwrites `documents.doi` from page 1.
- *Not chosen:* a separate table plus `coalesce(...)` in every reader. With nine readers, one would be missed.

## Design

### Schema v18

```sql
-- DOIs not found on page 1: learned from a Crossref title match, or set by the owner.
-- Owner rows are owner data: never rewritten by a rebuild. documents.doi holds the
-- effective DOI (see precedence), so every reader of documents.doi sees these.
CREATE TABLE doc_doi (
    doc_id   TEXT PRIMARY KEY,
    doi      TEXT,              -- lowercase; NULL only for owner rows: "this document has no DOI"
    source   TEXT NOT NULL CHECK (source IN ('crossref-title', 'owner')),
    evidence TEXT,              -- crossref-title: the Crossref title matched
    at       TEXT NOT NULL,
    CHECK (doi IS NOT NULL OR source = 'owner')
);
```

No foreign key, like `concept_knowledge`: a row that outlives its document has no effect.

### Precedence (the effective DOI written to `documents.doi`)

1. **owner** row: its DOI, or NULL for "none". This also overrides a page-1 DOI, which can be wrong (page 1
   sometimes carries a cited DOI).
2. the **page-1** DOI (`find_article_doi`, as now).
3. a **crossref-title** row.

One function, e.g. `effective_doi(page1, row)`, used by ingest, the matcher and `meta`.

### Ingest

At ingest/pdf.py:345, `meta["doi"]` becomes the effective DOI: read the document's `doc_doi` row, if any, and
apply the precedence to the page-1 DOI. Nothing else in ingest changes.

**Kind** (*my call*, after the builder check): **any DOI makes a document in `articles/` an article, and
removing a DOI never makes one a book.** `provisional_kind` is given `page1 or effective`: a page-1 DOI that
the owner overrode with `none` still counts. This keeps kind stable: it never flips on a later re-extraction
because of a `meta` command. A kind change moves the vault note, and changes `related`, `held` and the matcher's
own filter, so it must not flip back and forth. (Today 2 documents in `articles/` are filed as books.)

### The matcher (new module `studyapp/corpus/doi_match.py`, run by the `crossref` stage)

After the lookups, `studyapp crossref` matches. It runs with `--offline` too, because matching asks nothing
online.

- **Documents:** `kind = 'article'`, `text_status = 'ok'`, `documents.doi IS NULL`, and no `doc_doi` row (an
  owner "none" or an earlier match is never revisited).
- **Records:** `crossref_works` with `found = 1`, a title of at least 2 words, a first author, a type that is
  not a book or a chapter (`BOOK_TYPES` from use/acquisitions.py, plus `book-chapter`), and a DOI no library
  document holds.
- **Match:** the record's normalized title equals a block of **1–4 consecutive non-empty lines** among the
  first **40 non-empty lines of page 1**, normalized the same way; **and** the first author's family name (its
  last word, normalized) is a word on page 1.
  - Normalizing means NFKC (PDF ligatures such as `ﬁ`), lowercase, then words of `[a-z0-9]`, joined by single spaces.
  - Matching whole lines is what keeps a title like *Model predictive control* from matching every
    paper title that contains it.
- **Ambiguity:** a document that matches two or more different DOIs gets none, and is counted and printed as
  ambiguous. A DOI that matches several documents is applied to each: they are copies of one paper, which
  `sweep` reports.
- **Writes:** per document, insert the `crossref-title` row (with the Crossref title as evidence), set
  `documents.doi`, and commit. Print each learned DOI (document title → DOI), so the pipeline log shows them,
  then a count line.

### `studyapp meta <doc> --doi VALUE`

- `--doi 10.xxxx/…` writes an owner row and sets `documents.doi`. The value is cleaned (`clean_doi`), lowercased,
  and must be a whole match of `DOI_RE`; otherwise the command exits with a message. If another document
  already has that DOI, it prints a warning naming that document, but still writes: the file may be a second copy.
- With a DOI, on a document from `articles/` (`source_path` starts with `articles/`) filed as a book, it also
  sets `kind = 'article'` now, as ingest would, and prints that it did. The next pipeline run moves the note and
  updates `related`. Books from `books/` stay books.
- `--doi none` writes an owner row with NULL and clears `documents.doi`. It never changes `kind`. This is how a wrong match is undone,
  and the matcher won't apply it again.
- `--doi reset` deletes the document's `doc_doi` row and restores the page-1 DOI: `find_article_doi` on the
  document's first page from `pages`. The matcher may then learn a DOI again on its next run.
- No run lock, like the rest of `meta` (owner writes are quick).
- The output gains a line: `doi: 10.… (page 1 | learned from Crossref title | set by you)`, or
  `doi: none (set by you)`.

### Report and CLI

- `acquisitions.md` header line: `· N DOIs learned from Crossref titles`.
- New closing section **"DOIs learned"**: one line per `crossref-title` row, newest first. Each line has the
  library document (vault link), the DOI (link), the Crossref title matched and the date. A line above the list says how
  to undo one: `studyapp meta <hash> --doi none`. *My call:* a second short list, "DOIs you set", shows the
  owner rows, so every DOI that didn't come from page 1 is in one place.
- `studyapp acquisitions` (terminal) ends with `N DOIs learned from Crossref titles (listed in the report)`.

### Effects on other stages (no code change needed; check them in tests or by hand)

- **`missing` / acquisitions:** a learned DOI is held, so the paper leaves the list. Plastics' self-citation
  no longer counts, because the paper is no longer missing.
- **`related`:** its fingerprint hashes each document's DOI (index/related.py:75), so a learned DOI causes one
  rebuild on the next run (about 4 min) and adds the new citation links.
- **`export`** shows the DOI link on the next run.

### Dedupe: compare DOIs without case (a code change, found by the builder check)

The goal is that a later download whose page 1 shows a learned DOI is caught by dedupe's DOI tier. That tier
compares DOIs **case-sensitively** (prep/dedupe.py:113, `WHERE doi = ?`), and so does `sweep`'s DOI group
(line 171, `GROUP BY doi`). But a learned DOI is lowercase, and a page-1 DOI is stored as printed: Kluwer prints
`10.1023/A:1010933404324`, and 16 DOIs in the DB are mixed-case today. So both comparisons become
`lower(doi)`: `WHERE lower(doi) = lower(?)`, which uses the existing index `documents_doi_lower`, and
`GROUP BY lower(doi)`. `_other_doi` already lowercases.
- **`enrich` (article_meta)** is not re-run: it is keyed on the text hash, and it uses the DOI only for
  Elsevier journal codes, which learned DOIs almost never are.
- **citations:** the stored citations of a document that prints its own DOI (Plastics) keep that self-row. Every
  query already skips self-links (`cited_by`, `cited_by_counts`, `related`). Re-parsing isn't worth it.

### Pipeline and docs

- `run_pipeline.bat`: the `crossref` help and comment lines mention that it also learns the DOIs of downloaded
  papers, and runs offline. Keep CRLF.
- `docs/usage.md` (`meta --doi`, what `crossref` does), `docs/architecture.md` (`doc_doi`, precedence),
  CLAUDE.md (status row, schema v18), `docs/findings.md`: classic and Kluwer papers print no DOI;
  Science Advances prints it at the end; a document can cite its own DOI.

## Constraints

- Schema change through a new `SCHEMA_V18` migration; the DB holds real data.
- Owner rows are never written by the matcher or by ingest. The matcher writes only `crossref-title` rows, for
  documents without a row.
- The `crossref` stage already holds the run lock; `meta` doesn't take it.
- Read-only commands opened on a v17 DB see no `doc_doi` table: the report treats it as empty, as
  acquisitions does for `crossref_works`.

## Tests (at least)

- The matcher matches a title split over two lines with the author on page 1. It does not match when:
  - the author is missing;
  - the title is only part of a line;
  - the title is past line 40;
  - the record is a book;
  - the document already has a page-1 DOI or an owner row.
- A document matching two DOIs is skipped as ambiguous. One DOI matching two documents is applied to both.
- Re-ingesting a document keeps its learned DOI and its owner DOI. An owner "none" beats a page-1 DOI.
- Kind:
  - `meta --doi` on a long `articles/` document filed as a book makes it an article, and re-ingest keeps it one.
  - `--doi none` on a long article with a page-1 DOI leaves it an article, before and after re-ingest.
- Dedupe catches an incoming file whose page-1 DOI differs from a library DOI only in case. `sweep` groups them.
- `meta --doi`: sets the DOI, warns about a DOI another document holds, refuses one that isn't a DOI, and
  `none` and `reset` work as described.
- After a match, `missing()` and `acquisitions()` no longer list the paper, and the report lists it under
  "DOIs learned".
- A v17 DB migrates to v18.

## Trial on the real library (2026-12-14, read-only prototype of the rule)

- **Articles:** of the 125 articles with no DOI, the rule matches exactly **3**, all right: *Random Forests*
  (`10.1023/a:1010933404324`), *Differential Evolution* (`10.1023/a:1008202821328`) and *Production, use, and
  fate of all plastics* (`10.1126/sciadv.1700782`).
- **A looser rule fails:** "the title appears anywhere in page 1's text" also matched 10 wrong ones (the book
  *Model Predictive Control* inside paper titles; *Design and implementation of …* prefixes).
- **Books:** the same rule over a book's first 8 pages gives 10 matches, mostly wrong. Zadeh's *Fuzzy sets*
  matched two fuzzy-logic books, and one handbook DOI matched two different handbooks. That's why books are
  left to `meta --doi`.

## Left to the builder

- Module and function names; whether the 40-line and 4-line limits become named constants (they should).
- The exact wording of messages and of the report lines.
- How `--doi reset` gets page 1, either from `pages` (page_no = 1) or from `doc_text` up to the first `\f`.
