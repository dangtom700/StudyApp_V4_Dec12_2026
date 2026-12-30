# Using StudyApp V4

The day-to-day manual: adding downloads, running the pipeline, and every `studyapp` command.
For what the stages compute and why, see [architecture.md](architecture.md).

- [Folders and settings](#folders-and-settings)
- [Adding new downloads](#adding-new-downloads)
- [The pipeline script](#the-pipeline-script)
- [Command reference](#command-reference)
- [Your own data](#your-own-data)
- [Things that catch you out](#things-that-catch-you-out)

## Folders and settings

StudyApp works on a **project folder** (`STUDYAPP_ROOT`) that holds the repo next to the PDFs and the vault:

```
<STUDYAPP_ROOT>/
  StudyApp_V4_Dec12_2026/    this repo
    data/studyapp_v4.db      the database (SQLite, WAL; git-ignored)
    data/vectors/            the TF-IDF index and concept profiles
    examples/PROMPT.txt      default input of `studyapp query`
  articles/                  article PDFs, <sha256>.pdf once added
  books/                     incoming book PDFs (library books can live on an archive drive)
  notes/                     the Obsidian vault written by `export` and `prompts`
```

Settings live in `.env` at the repo root (copy [`.env.example`](../.env.example)):

| Key | Meaning | Default |
|---|---|---|
| `STUDYAPP_ROOT` | the project folder; the only absolute path. Paths stored in the DB are relative to it | the folder containing the repo |
| `V4_DB` | the database, relative to the repo unless absolute | `data/studyapp_v4.db` |
| `ARTICLES_DIR`, `BOOKS_DIR` | the PDF folders, relative to `STUDYAPP_ROOT` | `articles`, `books` |
| `BOOK_ARCHIVE_DIR` | an absolute folder where book PDFs are parked (e.g. an external drive). Books are looked for in `BOOKS_DIR` first, then here | `D:/` |

Every stage prints its progress each time 1000 more documents are done, and when it finishes. To change that,
edit `PROGRESS_EVERY` in [`studyapp/config.py`](../studyapp/config.py).

A document's id is the `<sha256>` stem of its file name: the hash of its bytes when it was added. Every
command that takes a document accepts that hash, a unique prefix of it, or a DOI.

## Adding new downloads

1. Drop new PDFs into `articles/` or `books/` under their download names. Anything not yet named
   `<sha256>.pdf` counts as **incoming**.
2. Run the whole pipeline (`scripts\run_pipeline.bat`) or just `studyapp add articles` / `studyapp add books`.
3. Open `notes/` in Obsidian.

`add` runs, in order: **retractions** (retracted papers already in the library are removed, and retracted
incoming files deleted: see [below](#library-intake)) → **dedupe** (incoming files already in the library are
deleted, their names recorded first) → **compress** (Ghostscript, verified, never twice) → **hash** (rename to `<sha256>.pdf`) →
**ingest** (text page by page) → **enrich** (article metadata and cited DOIs) → **vectors** (TF-IDF index).
Each step also runs on its own. `--dry-run` shows what would happen and changes nothing.

Ingesting books needs the archive drive connected, if you use one.

## The pipeline script

`scripts\run_pipeline.bat` (Windows) runs the stages below in order, each only if it is switched on.
Every stage is incremental: it skips work whose inputs haven't changed, so a run on an unchanged library
takes minutes. It stops at the first failing stage (exit code 1). Finished work isn't redone on the rerun.

| Stage | Runs | On by default |
|---|---|---|
| `articles` | `add articles`: retracted papers out of the library and of the new downloads first, then the new downloads, dedupe to vectors | yes |
| `books` | `add books`, the same (skipped with a warning if the archive drive is missing) | yes |
| `vocab` | concepts from article keywords | yes |
| `profiles` | concept profiles and Wikipedia concepts (~3 min) | yes |
| `tag` | concept tags per chunk and document (~16–21 min when it retags) | yes |
| `related` | recommendation candidates per document (~4–5 min when inputs changed) | yes |
| `fts` | full-text search index | yes |
| `define` | mined definitions and Wikipedia leads (~16–25 min when the profiles changed) | yes |
| `export` | the Obsidian vault | yes |
| `prompts` | reading lists for the prompts in the vault (~2 min) | yes |
| `crossref` | look up the papers you cite but lack on Crossref, and which of them were retracted; ask doi.org whether those Crossref doesn't know exist at all (cached; not asked with `--offline`), then learn the DOIs of those you downloaded | yes |
| `reports` | report notes in the vault: coverage, acquisitions, trends and the reading queue, whose ticks it stores (under a minute) | yes |
| `evalbooks` | fuel-cell book check (seconds) | no |
| `eval` | article hold-out P@5 / R@10 (minutes) | no |
| `review` | print the queue of doubtful tags | yes |
| `stats` | corpus counts | yes |

Retracted papers leave first: `add` removes them from the library and deletes retracted downloads before
anything else runs, so the later stages never see them. A run without `articles` and `books` (e.g.
`-all +export`) skips that check; `studyapp retracted` runs it alone.

New articles change the keywords, so they trigger the whole chain (vocab → profiles → tag → define).
New books alone skip `vocab`. Only the concept pages need `define`, so `-define` gives a quicker run and
the definitions catch up on a later one.

```
scripts\run_pipeline.bat                      the stages switched on (RUN_ lines at the top of the script)
scripts\run_pipeline.bat -books +evalbooks    switch stages off/on for this run
scripts\run_pipeline.bat -all +fts +export    only these stages
scripts\run_pipeline.bat --force define       redo one stage from scratch (also switches it on)
scripts\run_pipeline.bat --dry-run            what `add` would do; change nothing
scripts\run_pipeline.bat --log                stage output to logs\pipeline_<time>.log
```

Other options: `--offline` (ask Wikipedia and Crossref nothing; cached answers still used), `--jobs N` (worker processes, default 10),
`--env NAME` (conda environment, default `StudyAppV4`), `--out DIR`, `--related N`, `--no-articles` and
`--prune` (passed to `export`), `--keep-going` (carry on after a failed stage). `--help` lists everything.
Edit the defaults in the `RUN_…` and option lines at the top of the script, but not while it is running:
cmd.exe reads a batch file as it goes.

## Command reference

Run `studyapp <command> --help` for every option. Commands marked 🔒 take the run lock (see
[below](#things-that-catch-you-out)).

### Library intake

```
studyapp add articles|books [--dry-run] [--offline] [--jobs N] [--preset ebook]   🔒 retractions → dedupe → compress → hash → ingest → enrich → vectors
studyapp retracted [articles|books] [--dry-run] [--offline] [--force]  🔒 remove retracted papers from the library, delete retracted downloads
studyapp dedupe articles|books [--dry-run] [--threshold 0.95]          🔒 delete incoming files already in the library
studyapp compress articles|books [--dry-run] [--library] [--preset P] [--limit N]   🔒 Ghostscript, in place
studyapp hash articles|books [--dry-run]                               🔒 rename incoming files to <sha256>.pdf
studyapp ingest articles|books [--force] [--jobs N] [--limit N]        🔒 extract text page by page
studyapp vectors [--force]                                             🔒 tokenize and rebuild the TF-IDF index
studyapp titles [--dry-run] [--force]                                  🔒 titles from the PDF metadata or first page
studyapp sweep                                                         🔒 report library duplicates (changes nothing)
```

- **retractions** (`add`'s first step, or `retracted` alone) keeps retracted papers and retraction notices out
  of the library, so nothing downstream (vocabulary, definitions, tags, recommendations, the vault) learns from
  them. A paper counts as retracted when its download name or title starts with `RETRACTED`, `WITHDRAWN` or
  `Retraction notice` or `Withdrawal notice`, when page 1 opens with such a heading or carries the `RETRACTED` watermark, or when
  Crossref lists a retraction, withdrawal or removal for its DOI (from the publisher or Retraction Watch;
  errata and expressions of concern don't count). Crossref's flag is acted on only when the document's title
  agrees with Crossref's title for that DOI; otherwise it is printed as *title disagrees* and left alone.
  Library documents found retracted are **removed**: their PDF is deleted, their rows go, and their names and
  bytes are recorded in `retractions`, so a re-download is deleted at the door even offline. Each DOI is asked
  once (the first run asks about every library DOI: ~10 minutes), and asked again after 90 days, 2,000 a run,
  to catch later retractions. `--offline` asks nothing; `--force` asks about every DOI again. `retracted` also
  rebuilds the vectors when it removed something.
- **dedupe** compares each incoming file with the whole library in tiers: SHA-256 (also of the
  file a document was compressed from) → file name → DOI → original size and page count, if the title or text
  agrees too → text hash → fuzzy text match. A file-name, size or fuzzy match is overruled when the two DOIs differ.
- **compress** never compresses a file twice (a ledger is kept in the DB). `--library` also compresses
  library files never compressed before. `--force` ignores the ledger: it's lossy, so images degrade on
  every pass.
- **titles** completes article titles that download names cut at ~50–60 characters, and names documents
  that arrived with no usable name. `add` already does this for new downloads.

### Enrichment and citations

```
studyapp enrich [--force]                       🔒 article journal, year, dates, abstract, keywords + cited DOIs
studyapp cite <doc>                             what a document cites and what cites it, within the library
studyapp missing [--min 5] [--top 50] [--csv FILE]   the papers your documents cite most that you don't have
```

### Where the library is thin

```
studyapp coverage [--top 30] [--flag F] [--csv FILE]   concepts with high demand and few substantive sources
studyapp reports [--vault DIR] [--min 6]        🔒 notes/reports/: coverage, acquisitions, trends and the reading queue, linked to the concept notes
```

- **coverage** ranks every active concept by *demand* (articles whose authors chose it as a keyword)
  against *supply*: substantive books, plus half for each substantive article in which the tagger found
  it. A document is substantive when the concept is its author keyword, the tagger found it in at least 3
  of its chunks, you accepted the tag, or it is substantive for a narrower concept. Your rejected tags
  don't count. Flags: `wiki-only` (only Wikipedia defines it well), `no-definition`, `no-book` (no
  substantive book), `few-sources` (at most 2 substantive documents). `--flag no-book` lists only those;
  `--csv` writes every concept with all its counts. It only reads, so it works during a pipeline run.
  Generic keywords that rank high (*renewable*, *experimental*) are candidates for a vocabulary fix.

### What is rising

```
studyapp trends [--concept C] [--list rising|falling|new|steady|sparse] [--top 20] [--csv FILE]
```

- **trends** counts, per half-year from 2023H1, the articles that have a concept as an author keyword
  (dated by accepted date, else received date), as a share of that half-year's articles, and compares the
  last 2 half-years with the 4 before: **rising** (share at least doubled), **falling** (at least halved),
  **new** (no earlier article, at least 5 now), **sparse** (fewer than 8 articles in all). Rising and
  falling list the bigger moves on more articles first (the change × log2(1 + articles)). The current
  half-year is marked `*`. `--concept PEMFC` shows one concept's counts and shares. These are trends in
  what you collect: a batch of downloads on one topic shows up as rising. Your articles are nearly all from
  2025–2026, so there is no decade-long view. Reads only.

### What to learn next

```
studyapp queue [--top 20] [--vault DIR]        the concepts you haven't ticked, each with a book and an article
studyapp flashcards [--out FILE] [--vault DIR]  Anki cards for the concepts your library defines (data/anki.txt)
```

- **queue** lists the gaps in what you know: active concepts that your articles' authors chose as keywords,
  most articles first, leaving out those you ticked in `notes/reports/queue.md`. Each has its definition,
  the book that treats it most closely (most tagged chunks, favouring a book focused on it over a handbook
  with a chapter on it) with 40 pages to start at, and an article (a review when there is one). In the note,
  tick `[x]` when you know a concept and `[-]` when it doesn't interest you. The next `studyapp reports`
  stores your ticks and moves the concept to *Known* or *Not interested*; untick it there to bring it back.
  `queue` applies the note's ticks before they are stored, and only reads. Ticking a broad concept
  (*fuel cell*) doesn't clear its narrower ones (*PEM fuel cell*). A wrong book (an acronym the tagger
  matched: *PCM* in a telemetry book for *phase change material*) goes with
  `studyapp review reject <hash> <concept>`.
- **flashcards** writes one Anki card per active concept learned from article keywords that has a definition
  from your library: a manual one, or a mined one scoring at least 0.2. Concepts with only a Wikipedia lead or
  no definition get no card, nor do concepts ticked `[-]` in the queue note (also ticks not yet stored). Front: the concept. Back: the
  definition, the book or article and page it was mined from, and the queue's book to read more. Each acronym
  gets its own card (*MPC* → *Model predictive control*). Cards are tagged `known` or `open` from your queue
  ticks, and `acronym`. In Anki, *File → Import* the file (deck *StudyApp*). Each card is keyed to its concept
  id, so importing a fresh file updates the cards and keeps your review history. Reads only, ~15 s.

### What has been done on a topic

```
studyapp dossier <concept> [--per 15] [--settings 8] [--vault DIR]   a note of quotes and citations (notes/dossiers)
```

- **dossier** writes `notes/dossiers/<Concept>.md`, for writing a synthesis or review: what your articles'
  authors say they did with the concept, newest first. Each article is quoted from its abstract (the sentence
  where the authors state their contribution, then the first finding after it) with its citation: title,
  journal, year, DOI (author names aren't stored), and a link to its note. Articles are grouped by setting,
  their most specific other keyword shared by at least 3 of them (*Building*, *Electric vehicle*), up to 8
  settings and 15 articles each; the rest go under *Other settings*, which for a wide concept is most of them
  (`--settings 20` shows more). Then the works these articles cite most, those not in your library marked
  (worth gathering; titles from `studyapp crossref` when it has run), and a book to read for background. Your
  local articles only; a paper held twice counts once; tags you rejected leave it. Write your synthesis below
  the marker line: a rerun keeps it. Reads the DB only, ~10 s.
  `studyapp dossier MPC` · `studyapp dossier "PEM fuel cell" --settings 15`

### Evidence for a question, and ideas

```
studyapp synth "<question>" [--about TOPIC] [--also WORDS] [--no-nli] [--no-ideas] [--vault DIR]
                                                🔒 a note of quotes that answer it (notes/syntheses/evidence)
studyapp synth --get-models                     🔒 once: download the entailment model (~250 MB)
studyapp synth --eval                           🔒 how many articles of your own syntheses the search finds
studyapp ideas <concept> [<concept>] [--top N] [--quotes]   concepts your articles never pair, and what joins them
studyapp ideas --eval [--year 2026]             would older articles have predicted that year's new pairs?
```

- **synth** writes `notes/syntheses/evidence/<Topic> - <Question>.md`, in about a minute. It writes no prose:
  every sentence in quotation marks is a document's own text with its page, checked against the stored text
  before the note is written (PDF line-break hyphens stay: *degrada- tion*). Sections: *At a glance* (paper,
  year, setting, finding), themes, trade-offs the authors state, possible conflicts, sentences that may say
  the same, gaps, and ideas to check. `--about` names the topic when the question doesn't ("Which control
  strategy buys the most component life?" needs `--about "model predictive control"`); `--also` adds words to
  search for.
- **Ticks:** `[x]` keeps a quote in every later run of the same question, `[-]` drops it for good (it moves to
  *Dropped*, where clearing the mark brings it back). Ideas take the same ticks. Write your synthesis below the
  marker line: a rerun keeps it. A file of your own at that path is never overwritten.
- **Without the model** (`--no-nli`, or before `--get-models`) possible conflicts come from opposite words alone
  (*increases* / *reduced*) and are often wrong; there is no *may say the same* section. With it, conflicts are
  rare, and about half of the *may say the same* pairs hold up: read both quotes. The model runs on this
  computer; nothing is sent anywhere.
- **ideas** is a list of leads, not findings: two concepts that share neighbours but no article. Most won't
  hold. "N passages name both" says how untried a pair is in the text. With two concepts it shows what joins
  them. Reads only, ~10 s.
  `studyapp ideas "PEM fuel cell" --quotes` · `studyapp ideas MPC fatigue`

### What to get next

```
studyapp crossref [--min 5] [--force] [--offline]   🔒 look up the missing papers on Crossref (asked once, cached),
                                                       then learn the DOIs of the ones you downloaded
studyapp acquisitions [--min 6] [--top 30] [--csv FILE]   the missing papers ranked for buying
```

- **acquisitions** starts from `missing` (cited by at least `--min` of your documents, not in the library) and
  ranks by the citers, with citers from your core topics (the concepts most of your documents cover) counting
  more. Each paper shows the concepts its citers share and *thin* for those no substantive book covers.
  Papers a library document may already be are marked *maybe in the library* (the report lists them apart,
  under *Maybe in the library already*): a book or article with the same whole title (books have no DOI; a
  paper can have two, e.g. Kluwer's and Springer's, or a conference and a journal version), or, for a cited
  chapter, its book. Check those before downloading: dedupe deletes a copy of what the library has.
  A match its own text confirms (the chapter is in the book's first 40 pages; page 1 of an article with another
  DOI names the first author) moves to *Held under another DOI or in a book*, where there is nothing to do; one
  the text contradicts goes back on the list.
  Titles, venues, years and authors come from `crossref`; before it has run, the text of a citing reference
  is shown. Reads only.
- **crossref** asks Crossref for 20 DOIs per request, once a second (~3,900 papers: about 3 minutes the first
  time), and caches every answer, so a later run asks only for new DOIs. It sends no personal details. It also
  records whether each paper was retracted; **acquisitions** (and the dossier's *works they cite most*) leave
  retracted papers out and say how many.
- **DOIs that exist nowhere:** a DOI Crossref doesn't know is asked once of doi.org (one a request, twice a
  second; cached in `doi_registry`). One registered elsewhere stays on the list (arXiv, EU reports and data
  sets are DataCite's); one doi.org doesn't know either was cut short when a reference list was read
  (`10.1007/978-3`, `10.3390/ijerph1`). It stood for several different works at once, so it ranked high:
  **acquisitions** and the dossier leave it out, and `acquisitions.md` says how many under *Left off*.
  So do they with a DOI of a **whole journal or series** (Crossref type `journal`): papers' DOIs cut back to
  their journal's, as 25 Cochrane reviews were to `10.1002/14651858`. doi.org knows those, so only the type
  tells them apart. And with a **ghost DOI**, a real work's DOI that reference managers paste onto unrelated
  references (the IPCC 2013 *Summary for Policymakers*: 34 citers, none meaning it). These are listed by hand
  in `GHOST_DOIS` (`studyapp/corpus/crossref.py`); add one there when the reference lists
  that cite it name other works.
- **Titles from Crossref** include the subtitle Crossref keeps apart (*Additive Manufacturing Technologies: 3D
  Printing, …*); a *maybe in the library* match tries the title with and without it. Records cached before
  subtitles were asked for are asked again once, on the next `crossref` (~4 minutes for ~4,000).
- **Titles from Crossref** are shown as plain text: its markup (`Ti<sub>3</sub>`, `<scp>`) and HTML entities
  (`&amp;`) are removed when the cache is read. A *maybe in the library* match ignores a footnote mark glued to
  the end of a Crossref title (*… A Unified View1*), and a cited chapter of 4 words or more also matches a
  book or article of its whole title (U-Net's container is the series *Lecture Notes in Computer Science*).
  One over 100 pages is the chapter's volume (the library's *U-Net …* is the 801-page MICCAI 2015 volume): it
  is shown as *its book*, with no `meta --doi` command, as the chapter's DOI isn't the volume's.
- `acquisitions.md` lists papers cited by at least 6 documents (`reports --min`, the same default as `acquisitions`;
  `crossref` looks up those cited by 5, so all of them are covered), the top 100 in full. A paper Crossref has no record of (arXiv, EU reports) is *maybe in
  the library* when two references citing it give the whole title of an article you have.
- **Downloaded a paper from the list but it stays on it?** Its PDF shows no DOI on page 1 (classic papers
  print none, Science Advances prints it on the last page). An arXiv PDF gets arXiv's DOI from the
  `arXiv:1706.03762v7 [cs.CL]` stamp in its margin; `crossref` also reads page 1 again, once, for articles
  ingested before a page-1 rule changed (no DOI, the DOI marked `DOI of original article` in a corrigendum, or a misread one such as `10.1115/1.1648308#`) and prints
  each change as `page 1: … -> …`. After the lookup, `crossref`
  (with `--offline` too) gives a DOI-less article the DOI of a listed paper whose title fills whole lines of
  its page 1 (near the top, for a title under 4 words) and whose first author's surname is on that page; it then leaves the list, and
  `acquisitions.md` lists it under *DOIs learned*. A wrong one: `studyapp meta <hash> --doi none`. Books, and
  papers Crossref doesn't know, get theirs by hand (the *Maybe in the library already* section prints the
  command for a document without a DOI): `studyapp meta <hash> --doi 10.1201/9781003333760`.

### Concepts

```
studyapp vocab [--force]                        🔒 M1: concepts from article keywords
studyapp profiles [--force]                     🔒 M2: concept profiles + Wikipedia concepts (~3 min)
studyapp define [--force] [--offline] [--jobs N]   🔒 M2: mined definitions, Wikipedia fallback (runs profiles first)
studyapp concept <label|acronym> [--show 10]    a concept: definitions, labels, broader/narrower/related, top documents
```

Example: `studyapp concept PEMFC` shows the merged concept *proton exchange membrane fuel cell*, its
spellings, definitions with their source page, and its top books and articles.

### Tagging and review

```
studyapp tag [--force] [--jobs N]               🔒 M3: concept tags per chunk, rolled up per document
studyapp tags <doc> [--top 20]                  a document's tags and where each starts
studyapp review [--top 50]                      doubtful tags worth a look
studyapp review accept|reject <doc> <concept>   your verdict, kept across every rebuild
studyapp eval [--grid] [--share 0.2] | --books  🔒 tagger quality: article hold-out, or the fuel-cell book check
```

### Search and reading

```
studyapp search WORDS... [--concept C] [--kind book|article] [--year-from Y] [--year-to Y] [--top 20]
studyapp query [FILE] [--top N] [--all] [--kind K] [--explain] [--year-from Y] [--year-to Y] [--journal TEXT] [--no-passages]
studyapp recommend <doc> [--top 10] [--kind K] [--include-read]
studyapp fts [--force]                          🔒 build the full-text index (incremental)
studyapp related [--force]                      🔒 store every document's recommendation candidates
```

- **search** finds exact words: all words are required, a quoted group is a phrase, and FTS5 syntax
  (`OR`, `NOT`, `NEAR`, `pem*`) works. Each hit shows its best page and sentence, plus concept facets. A
  document that matches only in its reference list ranks last.
  `studyapp search "cathode flooding" --kind book`
- **query** ranks the library against a free-text prompt (essay length is fine) by TF-IDF cosine. The
  prompt is read from a file, by default [`examples/PROMPT.txt`](../examples/PROMPT.txt), and lines starting with
  `#` are ignored. It prints the rank, score, kind, hash and original name, then journal · year · cited-by
  count and the best page with a snippet. Year and journal filters drop documents with no article
  metadata (books).
- **recommend** reads the candidates stored by `related`, skips documents you've marked read, favours
  higher-rated ones and explains each pick ("shares *PEM fuel cell*, *thermal management*"). A document
  added since the last `related` run has no list yet.

### Obsidian vault and reading lists

```
studyapp export [--out DIR] [--no-articles] [--related N] [--prune]   🔒 concept, book and article notes
studyapp prompts [--vault DIR] [--top 30] [--no-passages]             🔒 a reading list per prompt note
studyapp prompts --eval [--grid]                🔒 measure the prompt ranking on your ticks (writes nothing)
studyapp prompts --import-baseline DIR | --import-list PROMPT FILE   🔒 V2/V3 results; a curated list as judgements
```

- **export** writes `notes/concepts/`, `notes/books/` and `notes/articles/` with frontmatter (doc id,
  kind, DOI, tags) and relative links, so the concept notes act as a glossary. Text you write below a
  note's marker line is kept on every export, and a renamed note keeps your text because notes are matched
  by the id in their frontmatter. `--related N` adds N recommended documents to each note. `--prune`
  deletes generated notes that are no longer produced and that you didn't write in.
- **prompts** reads each note in `notes/prompts/prompts/` (a topic or project description) and writes
  `notes/prompts/results/<name>.md`: 30 books and 30 articles with matching sections, shared concepts and
  the best page. Tick entries `[x]` (relevant) or `[-]` (not relevant). Ticks are read back before each
  run, and `[-]` entries leave the list.

### Your notes and maintenance

```
studyapp meta <doc> [--status unread|reading|read] [--rating 1-5] [--note TEXT] [--doi DOI|none|reset]
              [--title TEXT|reset]
studyapp stats
studyapp import-legacy                          🔒 one-off V2/V3 import (done; finds nothing now)
```

## Your own data

These are never rewritten by a rebuild. They are applied when results are read, so they take effect
without one:
- reading status, ratings and notes (`meta`);
- DOIs you set (`meta --doi`: a DOI the PDF doesn't show, kept across re-extraction; `none`: the document has
  no DOI, which also undoes a wrong match; `reset`: back to page 1's);
- titles you set (`meta --title`: for a download name that is cut short, mistyped or wrong; it wins over the
  name and the PDF's title field, through re-extraction and `titles --force`; `reset`: back to the name's).
  The vault note takes the new name at the next `export`;
- tag verdicts (`review accept|reject`) and concepts you reject;
- manual definitions;
- prompt ticks in the vault;
- reading queue ticks (concepts you know or skip);
- quote and idea ticks in the evidence notes (`synth`);
- the record of retracted files kept out (`retractions`): what refuses a re-download;
- text you write in vault notes below the marker.

The database is also the only copy of 44 book texts whose PDFs no longer exist. **Back it up**
(`data/studyapp_v4.db`, ~25 GB).

## Things that catch you out

- **One writing stage at a time.** Commands marked 🔒 take a lock file next to the DB. A second one exits
  at once with "another studyapp stage is running (pid …: studyapp …)". Read-only commands, `meta` and
  `review accept|reject` work during a run.
- **A PDF that crashes or hangs the extractor** is reported as failed ("the extractor crashed on this
  file" / "timed out after 600 s") while the rest are extracted. Failures aren't stored, so it is retried
  on every `add`, costing up to 10 minutes each time: remove or replace the file.
- **Wikipedia problems never stop `define`.** A page that can't be fetched counts as missing.
  `--offline` skips Wikipedia entirely and still uses cached pages.
- **`run_pipeline.bat` must keep CRLF line endings** (`.gitattributes` enforces it). cmd.exe can miss a
  `:label` in an LF-only batch file.
