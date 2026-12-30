# StudyApp V4

A local research library for a personal collection of about **24,700 PDFs** (10,000 books and 14,700
journal articles). It reads every page and learns a **concept vocabulary from the keywords authors give
their own papers**. It then tags every ~1,000-word chunk of every book and article with those concepts.
On top of that come full-text search with the best page for each hit, "what to read next"
recommendations, a citation graph, and an **Obsidian vault** where concepts, books and articles link to
one another.

Everything runs offline on one machine: Python, SQLite and sparse matrices, with no server and no
embedding model. Wikipedia is used only as a fallback for definitions.

- [Features](#features)
- [How it works](#how-it-works)
- [At a glance](#at-a-glance)
- [Getting started](#getting-started)
- [Everyday use](#everyday-use)
- [Project layout](#project-layout)
- [Design notes](#design-notes)
- [History](#history)
- [Documentation](#documentation)

## Features

- **Intake that keeps the library clean.** New downloads are checked against the whole library in tiers:
  file hash, then file name, DOI, text hash and fuzzy text match. Duplicates are dropped, and the rest are
  compressed with Ghostscript (verified, never twice) and renamed to `<sha256>.pdf`. The original names
  are kept in the database.
- **Page-accurate text.** PyMuPDF extracts each page separately, so every chunk, search hit and tag knows
  its page. A PDF that crashes or hangs the extractor fails on its own and doesn't stop the run.
- **Article metadata and citations.** Journal, year, abstract and author keywords are read from the first
  page. Cited DOIs come from the reference lists, books included: about 950,000 citations, with
  `missing` listing the papers your library cites most but doesn't have.
- **A concept vocabulary learned from authors.** Author keywords are normalized, and acronyms are matched
  to their expansions found in the text (Schwartz–Hearst). Spelling variants are merged, so *PEMFC*,
  *PEM fuel cells* and *proton exchange membrane fuel cell* become one concept. Each concept gets a
  broader/narrower hierarchy, a term profile, and **definitions mined from the library** (mostly from
  textbooks), with a Wikipedia lead as fallback. Wikipedia topics cover areas the articles don't.
- **Chunk-level tagging.** Each chunk is scored against every concept, combining label matches with
  cosine similarity to the concept's profile. The chunk scores are rolled up per document without
  favouring long books, and every tag says where in the document it starts. Doubtful tags go to a review
  queue. Your accept/reject verdicts survive every rebuild.
- **Search.** SQLite FTS5 over 1.28 M chunks: exact words, phrases and FTS5 syntax. Results show the
  best page and sentence, with concept facets and filters by kind, year and concept.
- **Free-text ranking.** Paste an essay-length prompt and get books and articles ranked by TF-IDF
  cosine, each with its best page.
- **Recommendations.** Each document's 30 best neighbours are stored, scored on text similarity, shared
  concepts and citations. Reading one takes milliseconds and comes with reasons ("shares *PEM fuel
  cell*, *thermal management*"). Your ratings and read status are applied when reading.
- **Obsidian vault.** Concept, book and article notes with frontmatter and relative links, so the
  concept notes act as a glossary. Text you add to a note is kept on every export.
- **Prompt reading lists.** Write a topic or project description as a note, and get a list of 30 books and
  30 articles with matching sections and the best page. Tick entries relevant or not: the ticks become
  judgements that measure and tune the ranking.

- **Evidence for a question.** Ask one, and get a note of verbatim quotes with their pages, grouped by theme,
  with the trade-offs authors state, gaps, and concept pairs no article of yours combines. It writes no prose:
  that stays yours. Ticked quotes survive every rerun.

## How it works

Four layers, in the spirit of library practice (corpus → authority file → indexing → use). Each arrow is a
CLI stage; each stage is **incremental**: it fingerprints its inputs and skips work whose inputs haven't
changed.

```mermaid
flowchart LR
  subgraph L1[L1 Corpus]
    A[new PDFs] --> B[dedupe · compress · hash]
    B --> C[ingest<br/>pages · chunks]
    C --> D[enrich<br/>metadata · citations]
    D --> E[vectors<br/>TF-IDF]
  end
  subgraph L2[L2 Vocabulary]
    F[vocab<br/>keywords → concepts]
    G[profiles<br/>term profiles]
    H[define<br/>mined + Wikipedia]
  end
  subgraph L3[L3 Indexing]
    I[tag<br/>chunk × concept]
    J[related<br/>stored neighbours]
  end
  subgraph L4[L4 Use]
    K[fts · search · query]
    L[export<br/>Obsidian vault]
    M[prompts<br/>reading lists]
  end
  D --> F --> G --> H
  E --> G
  G --> I --> J
  C --> K
  I --> K
  H --> L
  J --> L
  I --> M
```

The pipeline runs these stages in order: `add` → `vocab` → `profiles` → `tag` → `related` → `fts` → `define` →
`export` → `prompts`. On an unchanged library, a full run passes through in minutes. The full design is in
[docs/architecture.md](docs/architecture.md).

## At a glance

Measured on the author's library, 2026-12-05/06; rows with a later date were measured again on that date.

| | |
|---|---|
| Documents | 24,738 (10,038 books, 14,700 articles; 2026-12-23) |
| Pages · chunks | 3.31 M · 1.28 M (all with page spans, apart from 44 books with no PDF) |
| Concepts | 27,300 from 45,266 keyword uses; **2,350 active**, plus 1,960 from Wikipedia |
| Definitions | 72% of active concepts have one mined from the library (77% with Wikipedia) |
| Tagging | 6.1 M chunk tags; article hold-out **P@5 0.248, R@10 0.655**; strong fuel-cell books found in the top 10 in 26/31 |
| Recommendations | ~1.31 M stored pairs for 24,738 documents (2026-12-23); built in 11.6 min for 23,902 (2026-12-21); ~4 ms per lookup |
| Search | FTS5 over 1.28 M chunks; the index takes 2.1 GB; a query takes seconds |
| Vault | 5,538 concept + 10,038 book + 14,700 article notes (2026-12-23); 427k links, 0 broken (2026-12-05) |
| Database | SQLite, ~25 GB |
| Tests | 393 (pytest; 2026-12-23) |

Long stages, with 10 workers: retagging the library takes ~16 min, and mining definitions (it rescans
every page) ~16 min.

## Getting started

**Requirements**
- [conda](https://docs.conda.io/) (Miniconda is enough). Python 3.12, numpy, scipy, NLTK and PyMuPDF
  are installed by `env.yml`.
- [Ghostscript](https://ghostscript.com/) on `PATH`, for `compress` (tested with 10.07). Everything else
  works without it.
- Windows for `scripts\run_pipeline.bat`. The `studyapp` CLI itself is plain Python.

**Install**

```bash
git clone <this repo> StudyApp_V4_Dec12_2026
cd StudyApp_V4_Dec12_2026
conda env create -f env.yml        # creates the StudyAppV4 env and installs the package in editable mode
conda activate StudyAppV4
python -m nltk.downloader punkt_tab stopwords
cp .env.example .env               # then set STUDYAPP_ROOT
```

**Folders.** The repo sits inside a project folder (`STUDYAPP_ROOT`) next to the PDFs and the vault:

```
<STUDYAPP_ROOT>/
  StudyApp_V4_Dec12_2026/   this repo (data/ holds the database and index, git-ignored)
  articles/                 article PDFs
  books/                    book PDFs (or BOOK_ARCHIVE_DIR, e.g. an external drive)
  notes/                    the Obsidian vault the app writes
```

**First run.** Put PDFs in `articles/` and `books/` and run:

```bash
studyapp add articles
studyapp add books
studyapp vocab && studyapp profiles && studyapp tag && studyapp related
studyapp fts && studyapp define && studyapp export
```

On Windows, `scripts\run_pipeline.bat` does all of this in one go, and `--help` lists its options.

**Tests**

```bash
pytest                    # unit tests on fixtures
```

Tests marked `sources` use real library data and skip when it isn't there. `tests/golden/` holds the
frozen output of the previous version's tokenizer, which the new one must match exactly.

## Everyday use

| Task | Command |
|---|---|
| Add new downloads | `studyapp add articles` · `studyapp add books` (or the pipeline script); retracted papers are kept out |
| Keep retracted papers out of the library | `studyapp retracted --dry-run`, then `studyapp retracted` (also `add`'s first step) |
| Find exact words or a phrase | `studyapp search "cathode flooding" --kind book` |
| Rank the library against a long prompt | `studyapp query my_prompt.txt --top 20` |
| Look up a concept | `studyapp concept PEMFC` |
| See a document's concepts | `studyapp tags <hash or DOI>` |
| What to read next | `studyapp recommend <hash or DOI> --kind book` |
| What a paper cites, and what cites it | `studyapp cite <hash or DOI>` |
| Papers you cite most but don't have | `studyapp missing --min 5` |
| Where the library is thin | `studyapp coverage --flag no-book` |
| What to get next | `studyapp crossref` then `studyapp acquisitions --top 30` |
| Concepts rising and falling | `studyapp trends` · `studyapp trends --concept PEMFC` |
| What to learn next | `studyapp queue` · tick known concepts in `notes/reports/queue.md` |
| What has been done on a topic, as quotes to cite | `studyapp dossier MPC` → `notes/dossiers/` |
| Evidence for a question, as quotes by theme | `studyapp synth "<question>" --about MPC` → `notes/syntheses/evidence/` |
| Concept pairs your articles never combine | `studyapp ideas "PEM fuel cell" --quotes` |
| Anki flashcards | `studyapp flashcards`, then *File → Import* `data/anki.txt` in Anki |
| Rate or mark a document | `studyapp meta <hash> --status read --rating 5` |
| Give a document the DOI its PDF doesn't show | `studyapp meta <hash> --doi 10.xxxx/...` |
| Fix a document's title (a cut or wrong download name) | `studyapp meta <hash> --title "..."` |
| Check doubtful tags | `studyapp review` · `studyapp review reject <hash> <concept>` |
| Rebuild the vault | `studyapp export --related 10` |
| Corpus counts | `studyapp stats` |

A document can be named by its file hash, a unique prefix of it, or its DOI. Every command and option is
in [docs/usage.md](docs/usage.md).

## Project layout

```
studyapp/
  cli.py          the `studyapp` command: one subcommand per stage or tool
  config.py       paths from .env, thresholds
  db.py           SQLite schema, numbered migrations, stage fingerprints
  runlock.py      only one writing stage at a time
  text.py         the tokenizer and phrase normalizer
  prep/           dedupe, content fingerprints, Ghostscript compression, hash renaming
  ingest/         page-by-page PDF extraction, ids/DOIs, titles, article metadata
  corpus/         chunking, TF-IDF vectors, citations, full-text index, stats
  vocab/          keyword normalization, acronyms, clustering, hierarchy, profiles, definitions, Wikipedia
  index/          chunk tagger, document rollup, review queue, evaluation, stored recommendations
  synth/          a question to quotes by theme, conflicts, gaps and ideas
  use/            query, search, passages, concept pages, recommendations, Obsidian export, prompt lists
tests/            pytest suite (fixtures, golden tokenizer output)
scripts/          run_pipeline.bat
examples/         PROMPT.txt, the default input of `studyapp query`
docs/             architecture, usage, findings, code reviews
```

## Design notes

- **Content-addressed ids.** A document's id is the SHA-256 of its PDF when it was added, which is also
  its file name. DOIs and ISBNs are attributes, never keys, because two different PDFs can share a DOI.
- **Chunks without overlap.** Chunks of about 1,000 words record their page span and character offsets.
  Overlapping chunks would inflate counts and add nothing for tagging.
- **Sparse linear algebra, not engines.** The previous versions used C++ engines; here
  numpy/scipy sparse products do the scoring, in batches of documents. No corpus-wide dense matrix is
  ever held in memory.
- **Every stage fingerprints all its inputs.** It skips work whose inputs haven't changed, and stages
  whose output depends on the whole library rebuild whole when anything changes.
- **Your data is never rebuilt.** Ratings, read status, tag verdicts, manual definitions, prompt ticks and reading-queue ticks
  live in their own tables. They are applied when results are read, so they take effect at once and
  survive every rebuild.

What the real data taught along the way (DOIs broken across lines by zero-width spaces, reference lists
winning naive search, generic one-word concepts swamping the tagger, …) is written up in
[docs/findings.md](docs/findings.md).

## History

V4 merges and replaces two earlier projects:
- **[V2](https://github.com/dangtom700/StudyApp_V2_May18_2024)** handled books. It tagged whole books
  against ~2,000 hand-fetched Wikipedia articles, with no definitions, synonyms or page positions.
- **[V3](https://github.com/dangtom700/StudyApp_V3_Dec28_2024)** handled journal articles. It copied
  each paper's author keywords, which couldn't tag books, but its 29,941 distinct keywords turned out to
  be the most valuable output.

V4 is one pipeline for both. V3's keywords become the concept vocabulary, applied to every chunk of every
book, and Wikipedia is only a fallback. V4 was built in December 2026 and replaced both; their useful
data (name maps, compression ledgers, Wikipedia topics, labelled test books) was imported into its
database.

## Documentation

| Document | What's in it |
|---|---|
| [docs/architecture.md](docs/architecture.md) | the design: layers, schema, scoring formulas, milestones, verification |
| [docs/usage.md](docs/usage.md) | the manual: folders and settings, the pipeline script, every command |
| [docs/findings.md](docs/findings.md) | lessons from the real data, and why some code looks the way it does |
| [docs/code-reviews.md](docs/code-reviews.md) | review findings and how each was fixed |
| [CLAUDE.md](CLAUDE.md) | live status, conventions and gotchas for working on the code |
