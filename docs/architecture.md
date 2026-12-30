# StudyApp V4 architecture: one pipeline for books and articles, with concepts learned from article keywords

> Approved 2026-12-04; built through M4 by 2026-12-06. Current state and next steps: [CLAUDE.md](../CLAUDE.md).
> How to run it: [usage.md](usage.md). Lessons from building it: [findings.md](findings.md).
> V2 and V3, described under Context, were deleted on 2026-12-04/05; their paths below are kept as history.

## Context

- **V2** (`../StudyApp_V2_May18_2024`, about 9,400 books, 14 GB SQLite):
  - Tags whole books against about 2,025 **Wikipedia article bodies**, each turned into a stem vector (`wiki_topics/`, `topic_token`, C++ `FEATURE::label_topics`, `src/lib/feature.hpp:934`).
  - Topics have no definitions, synonyms or hierarchy. Tags apply to the whole book only.
  - The topic list depends on fetching and curating Wikipedia articles: this is the work to remove.
- **V3** (`../StudyApp_V3_Dec28_2024`, about 9,158 ScienceDirect articles, 7.6 GB SQLite):
  - "Tagging" means **copying the author Keywords block** from page 1 (`src/modules/topic_tags.py:5-29`), then padding it with Datamuse synonyms, which are noise.
  - Books have no Keywords block, so the tagger can't run on them. V3's own 837-page book has 0 tags.
  - What V3 does have is a valuable **output**: 29,941 distinct expert keywords, mostly energy, control and ML, 2,239 of them in ≥3 articles. They are split across spellings: `pem fuel cell`, `pemfc`, `proton exchange membrane fuel cell`, `… (pemfc)`, `pem fuel cells` are about 400 articles for one concept.
- **V4** (`StudyApp_V4_Dec12_2026`) is a **fresh rewrite**, now built (M0–M4) and running on its own:
  - One pipeline for both corpora.
  - V3's article keywords become a curated **concept vocabulary**. Each concept gets a term profile learned from its articles, plus definitions mined from those articles.
  - Book **chunks** are tagged against the concepts, and the results are rolled up to book level.
  - Wikipedia stays only as a **fallback**: for areas outside the article fields (V2 also holds books such as "Syntax of Dutch"), and as a last-resort definition.

Decisions confirmed by the owner (2026-12-04): hybrid vocabulary (articles first, Wikipedia fallback); chunk-level tags with rollup; definitions mined from articles, with the Wikipedia lead paragraph as fallback; fresh rewrite.

## Architecture: four layers, following library practice

```
 new downloads (books/, articles/)
        │ dedupe → compress → hash (prep/)
        │ ingest (PyMuPDF, per page) → enrich (metadata, citations)
                               │
                     L1 CORPUS: documents · pages · chunks · term vectors · FTS5
                               │
         ┌─────────────────────┴───────────────────────┐
  L2 VOCABULARY (authority file)                       │
   harvest author keywords → normalize → alias-merge   │
   → concepts(pref/alt labels, broader/related)        │
   → profiles (centroid vectors) → definitions          │
   + Wikipedia topics as a separate fallback source     │
         └─────────────────────┬───────────────────────┘
                     L3 INDEXING: chunk × concept scoring (lexical + vector)
                               → book-level rollup → confidence + provenance
                               │
                     L4 USE: review queue · search · recommendations · Obsidian export
```

**Stack:** Python 3.12, SQLite (WAL, FTS5), numpy/scipy.sparse, NLTK, PyMuPDF, pytest.
- Drop both C++ engines and the hard-coded MSYS2 path. Sparse matrix products cover the scoring and pairwise steps at this scale.
- V2 already does a sparse product in `src/modules/tf_idf.py:24` (`compute_item_matrix`), which shows the approach works.
- Bring back a compiled component only if profiling demands it.

### Package layout (`StudyApp_V4_Dec12_2026/`, as built)
```
studyapp/
  cli.py           the `studyapp` console script: one subcommand per stage or tool
  config.py        paths (.env), thresholds
  db.py            schema + SCHEMA_Vn migrations + build_state fingerprints (V3 pattern: src/db.py)
  runlock.py       one writing stage at a time (<db>.lock)
  text.py          ONE tokenizer (port of V3 src/modules/word_freq.py:24 + V2 banned_word list)
                   + phrase normalizer for keyword matching
  prep/            dedupe.py, fingerprint.py, compress.py (Ghostscript), hashing.py, common.py
  ingest/          pdf.py (per-page), identity.py (ids, DOIs, kind), names.py (download names),
                   titles.py, article_meta.py (journal, year, abstract, author keywords)
  corpus/          chunk.py, vectors.py (document TF-IDF, sparse), citations.py, crossref.py, fts.py, stats.py
  vocab/           build.py (`vocab`), normalize.py, acronyms.py, cluster.py, hierarchy.py,
                   profiles.py, definitions.py, wikipedia.py, define.py (`profiles` + `define`)
  index/           tagger.py (chunk scoring), rollup.py, review.py, evaluate.py, related.py (stored recommendations)
  synth/           question.py, evidence.py, claims.py, themes.py, relations.py, nli.py, discover.py,
                   pipeline.py, note.py, goldset.py (`synth`, `ideas`)
  use/             query.py, passages.py, search.py, concepts.py, recommend.py, prompts.py,
                   coverage.py, acquisitions.py, trends.py, queue.py, flashcards.py, dossier.py, export_obsidian.py, export_prompts.py, export_reports.py, display.py
tests/             one test module per area; golden/ holds the frozen V3 tokenizer output
scripts/           run_pipeline.bat (the whole pipeline, stage by stage)
```

## L1 Corpus

- **Identity:** `doc_id` = SHA-256 of the PDF bytes.
  - Both V2 and V3 already rename files to `<sha256>.pdf`, so books and articles share one id scheme and duplicates collapse.
  - DOI (V3 `extract_text.py:15-88` logic) and ISBN are stored as attributes, not keys.
  - This fixes V2's id being derived from the file name (`src/lib/updateDB.hpp:94`).
- **Titles:** from the original download names (first loaded from `books/_original_names.json` and V3's `data/article_hashes.json`, now in the `file_names` table), completed from the PDF metadata title when a download name is cut short or missing (`ingest/titles.py`).
- **Pages kept:** the new extractor stores one row per page. V2 (`pdf_to_txt.py:28`) and V3 both lost page boundaries.
- **Bootstrap** (superseded): the plan was to import V2's `data/raw_text/*.txt` and V3's `article_text` with `pages = NULL`, then re-extract lazily. Instead every PDF was extracted page by page (2026-12-04), so all chunks carry page spans. Only 44 books with no PDF kept V2's text (`text_status 'v2'`, no pages); `ingest` replaces it if such a PDF turns up.
- **Chunks:** about 1,000 words, **no overlap**. V2's 30% overlap inflates counts and gains nothing for tagging. Each chunk records `char_start/char_end` and `page_start/page_end` when known. Articles are chunked the same way.
- **Vectors:** sparse TF-IDF per chunk and per document. Vocabulary pruned by document frequency (keep stems in ≥3 documents and in <50% of documents). Stored as `.npz` matrices plus a `stem_index` table, instead of V2's 1.9M-row `relation_distance_filtered`.
- **FTS5:** index over chunk text. This replaces the V2 GUI's `LIKE '%kw%'` scan (`app/database_manager.py:195`).

### Schema (core)
```sql
documents(doc_id PK, kind CHECK(kind IN('book','article')), title, doi, isbn, page_count,
          source_path, text_status, ingested_at)
pages(doc_id, page_no, text, PRIMARY KEY(doc_id,page_no))
chunks(chunk_id PK, doc_id, seq, char_start, char_end, page_start, page_end, n_tokens)
chunks_fts USING fts5(text, content='', ...)      -- or external-content on a chunk_text table
concepts(concept_id PK, pref_label, source CHECK(source IN('article','wikipedia','manual')),
         support INTEGER, status CHECK(status IN('active','candidate','rejected')))
concept_labels(concept_id, label, kind CHECK(kind IN('pref','alt','acronym')), freq)
concept_relations(src, dst, rel CHECK(rel IN('broader','related')), weight)
concept_definitions(concept_id, text, source_kind CHECK(source_kind IN('mined','wikipedia','manual')),
                    doc_id, page_no, url, revid, fetched_at, score, is_primary)
doc_keywords(doc_id, raw_keyword, concept_id)     -- author keywords, provenance kept
chunk_concepts(chunk_id, concept_id, lex_hits, vec_score, score)      -- top-k per chunk
doc_concepts(doc_id, concept_id, score, coverage, n_chunks, first_chunk,
             origin CHECK(origin IN('author','inferred')))
tag_review(doc_id, concept_id, verdict CHECK(verdict IN('accept','reject')), at)  -- owner overrides, never overwritten
user_meta(doc_id, read_status, rating, notes, updated_at)            -- V2 book_user_meta pattern
related_docs(num PK AUTOINCREMENT, doc_id UNIQUE)                    -- small keys for doc_related, never reused
doc_related(seed, other, score, text_cos, concepts, cites, near_copy) -- stored recommendation candidates (v14)
prompt_judgments(prompt, doc_id, verdict, source, at)                 -- owner's ticks on reading lists (v15), never rebuilt
prompt_baseline(prompt, engine, rank, doc_id, score)                  -- the V2/V3 results for the same prompts (v15)
crossref_works(doi, found, title, container, year, type, authors, cited_by, fetched_at)   -- Crossref records of missing cited papers (v16)
concept_knowledge(concept_id PK, verdict CHECK(verdict IN('known','skip')), at)  -- owner's reading-queue ticks (v17), never rebuilt
doc_doi(doc_id PK, doi, source CHECK(source IN('crossref-title','owner')), evidence, at)  -- DOIs not on page 1 (v18)
build_state(stage PK, fingerprint)                                    -- V3 incremental-build pattern
```

## L2 Vocabulary (the main new work)

1. **Harvest** (built as part of `ingest/article_meta.py`, run by `enrich`): re-run the Keywords-block extraction on article text, with these fixes compared with V3 `topic_tags.py`:
   - stop at a spaced-out header ("a b s t r a c t" printed one letter per line; V3 turned it into the junk tags `a`, `b`, `s`… about 1,100 times);
   - reject tokens of ≤2 characters;
   - **drop the stemmed-abstract fallback** (it produces stems like `energi`) and **drop Datamuse**;
   - support Elsevier "Keywords:" blocks on one line, separated by `;` or `,`.
2. **Normalize** (`vocab/normalize.py`):
   - lowercase, NFKC, treat hyphens and spaces as the same;
   - strip trailing parenthetical acronyms, keeping each as an alias (`model predictive control (mpc)` → label + `mpc`);
   - singularize the head noun (`fuel cells` → `fuel cell`);
   - compute a normalized match key.
3. **Acronyms** (`vocab/acronyms.py`): run the Schwartz–Hearst algorithm over article text to collect `long form (SHORT)` pairs. This gives the `pemfc ↔ proton exchange membrane fuel cell` links, with counts.
4. **Cluster** (`vocab/cluster.py`):
   - union-find over these links: same match key, acronym pairs, and a known spelling variant (`pem` ↔ `proton exchange membrane` ↔ `polymer electrolyte membrane`, taken from acronym pairs);
   - the most frequent surface form becomes `pref_label`;
   - **keep a concept if it appears in ≥3 articles after merging**; otherwise mark it `candidate`, still searchable but not used for tagging.
5. **Hierarchy** (`vocab/hierarchy.py`):
   - `broader` when one label's tokens contain another label's tokens ending in the same head word (`nonlinear model predictive control` → `model predictive control`);
   - `related` from article co-occurrence, using PMI with a minimum count.
6. **Profiles** (`vocab/profiles.py`):
   - each concept's term profile is the centroid of the TF-IDF vectors of the articles tagged with it;
   - prune to the top ~300 stems, L2-normalize, store as a sparse matrix `concept × stem`;
   - this replaces V2's Wikipedia-derived `topic_token`.
7. **Definitions** (`vocab/definitions.py`):
   - collect candidate sentences from abstracts and introductions of member articles, matching patterns such as `^<label|alias> (is|are|refers to|is defined as) (a|an|the)…`, `<long form> (<ACRONYM>)`, `<label>, which …`;
   - score each by: label at the start of the sentence, 12–45 words, agreement with the concept profile (cosine), and how many different articles produce similar sentences;
   - keep the top 3, with `doc_id` and page; the best one is primary;
   - also generate a short summary: top stems plus the 3 most typical articles.
8. **Wikipedia fallback** (`vocab/wikipedia.py`, a port of V2's `fetch_article` / `_api_get` rate limiter, `src/modules/word_freq.py:383-414`):
   - **(a) definitions:** fetch the lead paragraph only (`exintro=1`) for active concepts with no mined definition, storing URL, revision id and fetch date;
   - **(b) coverage:** import V2's `wiki_topics/` as `source='wikipedia'` concepts with their own profiles. When a Wikipedia concept matches an article concept by label or alias, or by profile cosine ≥0.8, merge it in and keep its lead paragraph as a fallback definition. Wikipedia concepts that are left over tag only areas the article concepts don't cover.

## L3 Indexing (`index/tagger.py`, `index/rollup.py`)

- **For each chunk**, combine two signals:
  - **lexical:** count of concept label and alias matches in the normalized chunk text (token n-gram dictionary lookup over the concept labels, no extra dependency);
  - **vector:** cosine between the chunk vector and the concept profile, computed as a sparse `chunks × stems · stemsᵀ × concepts` product, batched per document.
  - `score = α·log(1+lex) + β·vec`. Keep the concept only if `lex ≥ 1` or `vec ≥ τ`, and store the top k=8 per chunk with both signal values, so every tag is explainable.
- **Rollup to book level:** `score = mean(top-3 chunk scores) × (1 + log(1 + coverage_chunks))`, plus `first_chunk` and page for "where it starts".
  - This avoids the length bias V3's own review measured (Spearman +0.42, `docs/engine-review.md:124`).
  - `broader` concepts inherit a discounted score from their narrower children.
- **Articles** get `origin='author'` tags from their keywords plus `inferred` tags from the same tagger.
- **Wikipedia concepts** are scored the same way, at a lower weight, and only when no article concept scores ≥ τ on the chunk.
- **Review queue:** document-level tags between τ_low and τ_high go to review. Owner decisions in `tag_review` always override machine tags and survive rebuilds.

## L4 Use

- **Search:** FTS5 chunk search with concept facets; a concept page lists its definition, aliases, broader/narrower concepts, top books (with chunk and page) and top articles.
- **Recommendations** (articles ↔ books, books ↔ books) are computed by a batch stage and read from the DB:
  1. **Build** (`index/related.py`, `studyapp related`, ~5 min for the library). Every document is scored against every other on three library signals:
     - text: document-vector cosine, divided by the seed's best non-copy cosine;
     - concepts: the IDF-weighted share of the seed's top 20 concepts that the other document has;
     - citation: one cites the other.

     The blend is 0.5 · text + 0.35 · concepts + 0.15 · citation. For each seed and kind, the best **30** scoring **≥ 0.25** go into `doc_related`, about 1.1 M rows. Near-copies (cosine ≥ 0.98) are stored apart. The work runs in blocks of 500 seeds (one dense 500 × N array at a time), committing per block.
  2. **Rebuild rule:** a document's list depends on the whole library, so any change to the inputs rebuilds every seed. The inputs are the vectors, tags, citations, DOIs, concept weights and the owner's tag rejections; the stage fingerprint covers them all.
  3. **Read** (`use/recommend.py`, `studyapp recommend`, export `--related`). No index is loaded and nothing is scored live:
     - apply the kind filter;
     - skip documents already read;
     - multiply by `user_meta` ratings, since owner data is applied when reading;
     - re-rank with MMR using the stored pair cosines;
     - explain each result ("shares *PEM fuel cell*, *thermal management*").

     A document added since the last build has no list: `recommend` says to run `studyapp related`, and the export leaves its Related section empty.

  Before stored candidates (2026-12-06), each query loaded the 128 MB index and scored the library live: ~0.4 s per document, ~3 h for a vault export. Tags are **not** spread along similarity edges (V2's `expand_degree` makes the over-connection problem worse).
- **Prompt reading lists** (`use/prompts.py`, `use/export_prompts.py`, `studyapp prompts`): the owner writes topic and project prompts as notes in `notes/prompts/prompts/`; each gets a generated `notes/prompts/results/<name>.md`.
  1. **Parse:** a `# Key: value` header keeps Topic/Project/Goal/Anchor (Goal and Anchor twice) and drops bookkeeping (Repo, Period, …). Sections come from headings, all-caps labels, or paragraphs. URLs, paths and dates are removed.
  2. **Rank:** a blend of four signals, with weights from `--eval --grid`.
     - text: prompt TF-IDF cosine, damped (rare stems dropped, term weights capped);
     - coverage: section cosines, each normalised by its best document;
     - concepts: the prompt's concepts, found the way the tagger finds them in a chunk;
     - title: cosine with the document's title.
  3. **Judge:** each entry is a checkbox (`[x]` relevant, `[-]` not relevant). Ticks are read back into `prompt_judgments` before each run, and `[-]` entries leave the list. The V2/V3 picks a list lacks are shown too, so both engines are judged on the same pool. `--eval` reports judged precision and recall for V4 against V2/V3.
- **Concept coverage** (`use/coverage.py`, `studyapp coverage`; vault note by `use/export_reports.py`, `studyapp reports` → `notes/reports/coverage.md`): where the library is thin. Read-only, ~10 s.
  - *Demand* = `concepts.support` (articles with it as an author keyword). *Supply* = substantive books + ½ × substantive articles the tagger found it in. Its own keyword articles are left out of the supply, because they are where the demand comes from. Ranked by `log1p(demand) − log1p(supply)`.
  - *Substantive*: an author keyword, ≥ 3 tagged chunks, an owner-accepted tag, or substantive for a narrower concept (transitively). A broad concept gets most of its documents by inheritance (`n_chunks` 0); without that last rule, *observer* looked uncovered despite its books on state observers. Owner rejections remove the document.
  - Flags: `wiki-only` (no manual or mined definition scoring ≥ `WEAK_MINED`, but a Wikipedia lead), `no-definition`, `no-book`, `few-sources` (≤ 2 substantive documents).
- **Acquisition list** (`corpus/crossref.py`, `use/acquisitions.py`; `studyapp crossref`, `studyapp acquisitions`; `notes/reports/acquisitions.md`): the papers `missing` finds (cited by ≥ 6 documents by default, held by none), ranked for buying.
  - Score = Σ over citing documents of 0.25 + 0.75 × centrality. A document's centrality is the mean core-ness of its top 5 concepts; a concept's core-ness is log1p(documents covering it substantively, as in coverage) over the largest such value. The number of citers counts most; citers from the library's core topics count more (the owner's choice over gap-filling).
  - Each paper lists the concepts ≥ 2 of its citers share, marks those with no substantive book as *thin*, and shows its Crossref record (title, venue, year, type, authors, world-wide citations) or else a citing reference's text.
  - *Maybe in the library*: a library document of the same kind whose title (also the title inside a library-genesis download name, and without a subtitle) equals the Crossref title. Books carry no DOI, so `missing` can't see that a cited book is held; requiring the kind keeps the article *Deep learning* off the book of that name.
  - Crossref: `/works?filter=doi:a,doi:b` with 20 DOIs per request, 1 request/s, through the Wikipedia client (throttling, Retry-After, never raising), generic User-Agent, no contact details. Every DOI asked is cached, found or not; a failed request caches nothing.
- **Concept trends** (`use/trends.py`, `studyapp trends`; `notes/reports/trends.md`): each active concept's share, per half-year from 2023H1, of the dated articles with an author keyword. An article is dated by its accepted date, else its received date; a year alone can't be placed. The owner's tag rejections apply.
  - `change` = log2 of the share over the last 2 half-years against the 4 before (+0.001 on both): rising ≥ +1, falling ≤ −1; *new* = no earlier dated article and ≥ 5 recent; *sparse* = < 8 in both windows. A half-year ending after today is partial.
  - Shares, not counts: the library grew from ~150 to ~2,400 articles a half-year, so every count rises (PEM fuel cell: 25 → 81 articles, 16% → 3% of them). And the window is recent because the articles are: 95% were published in 2025–2026 (2026-12-13).
- **Reading queue** (`use/queue.py`, `studyapp queue`; `notes/reports/queue.md`): the gaps in what the owner knows. A gap is an active concept with keyword demand that the owner hasn't ticked; gaps are ordered by demand. Ticks (`[x]` known, `[-]` skip) are read back from the note by `reports` into `concept_knowledge` (matched by position against the concept ids in the note's frontmatter, else by the concept note each line links to); `queue` applies them in memory without storing.
  - Book: over the substantive books (≥ 3 tagged chunks, or owner-accepted; rejected tags left out), the top 50 by tagged chunks, scored by chunks × √(chunks / the book's chunks), so a focused book beats a handbook with a chapter on it. Pages: the first 40-page stretch holding ≥ 80% of the most tagged chunks any stretch holds (a book on the concept throughout starts at its beginning).
  - Article: a review (title) first, then an author keyword, then the most tagged chunks. Definition: the primary's first sentence.
  - The broader links are not used: they are head-word based ("machine learning → learning"), so a broad tick doesn't clear narrower concepts.
- **Flashcards** (`use/flashcards.py`, `studyapp flashcards`; `data/anki.txt`): one Anki card per active article concept with a manual definition or a mined one scoring ≥ `WEAK_MINED`, minus the queue's `skip` ticks (the note's unstored ones too, as `queue` does); plus one card per acronym of those concepts. Back: the definition, where it was mined, and `queue.best_book`. Anki's text import format (`#guid column:1`, `#tags column:4`, `#if matches:update current`, deck *StudyApp*, note type Basic); guids `studyapp-c<id>` / `studyapp-a<id>-<ACRONYM>` from the stable concept ids, so a re-import updates the cards and keeps their reviews. Fields are HTML-escaped on one line.
- **Learned DOIs** (`corpus/doi_match.py`; schema v18 `doc_doi`): ingest takes a DOI from page 1 only. `doc_doi` holds the others: `crossref-title` rows from the matcher (run by `studyapp crossref`, offline too: a DOI-less article gets the DOI of a cached Crossref record whose normalized title equals consecutive whole lines of page 1, with the first author's family name on the page (footnote digits stripped); a title of 4+ words may be anywhere on page 1 over up to 8 lines (below line 40 with the author in the 5 lines after it), a shorter one within 4 of the first 40 lines; a document matching two DOIs gets none) and `owner` rows (`meta --doi`; NULL = no DOI). The effective DOI (owner > page 1 > crossref-title) is copied into `documents.doi`, so its readers need no change; ingest re-applies it after a re-extraction. Kind: any DOI makes an `articles/` file an article; after an owner's `none` a re-extraction keeps the kind. Dedupe and `sweep` compare `lower(doi)`.
- **Dossier** (`use/dossier.py`, `studyapp dossier <concept>`; `notes/dossiers/<Concept>.md`): the articles with the concept as an author keyword (owner rejects out; one per DOI), each quoted from its abstract: the first sentence with a contribution cue (`CONTRIB_RE`, else the first) and the first after it with a findings cue (`FINDING_RE`), cited by title, journal, year and DOI (no authors are stored). Settings: the articles' other active keywords shared by ≥ 3 of them, never the concept's broader or narrower ones; at most 8 by count, each article under its lowest-support one; the rest under *Other settings*; 15 newest each (accepted, else received, else year). Then the DOIs these articles cite most (labelled by the library title, the `crossref_works` title, or the reference text) and `queue.best_book`. Reads only; the note is written with `export_reports._put`, so the owner's text below `MARKER` is kept. Local data only (owner, 2026-12-13).
- **Idea synthesis** (`synth/`, `studyapp synth`, `studyapp ideas`; schema v24; `notes/syntheses/evidence/`): computed on demand for one question, a few hundred claims, never library-wide. [Design](superpowers/specs/2026-12-29-idea-synthesis-design.md).
  - Question → sub-queries (the whole, then the parts its wording splits into) → reciprocal-rank fusion of TF-IDF, abstracts, full text and concept tags, then feedback from the first results and up to three rounds of citation / `doc_related` neighbours (until a round changes < 5% of the pool); 80 articles and 15 books are read.
  - Claims are spans of `doc_text`, at most 4 per document and 160 in all; `claims.verify` compares each with the text and page and `synthesize` raises `NotVerbatim` rather than write a note. Themes: SVD + Ward clustering, named by their most telling concepts, never by the question's own; LexRank × score with MMR picks what is shown.
  - A conflict needs two findings from different papers with opposite directions for a shared word, and the NLI model's contradiction ≥ 0.9 when it is installed. Agreement needs entailment both ways ≥ 0.95. The model is an optional extra (`[synth]`: onnxruntime, no PyTorch), pinned by revision and SHA-256.
  - Ideas: two concepts with shared keyword neighbours (Adamic–Adar without hubs) and no shared article. `synth_claims` is replaced per run; `synth_judgments` and `idea_review` are owner data, keyed by a hash of the quote, not a chunk id.
- **Obsidian export:** `notes/books/<title>.md` and `notes/concepts/<pref_label>.md`.
  - Notes get YAML frontmatter (doc_id, kind, doi/isbn, tags) and `[[concept]]` links, so the concept notes become the glossary.
  - This matches the habit in `articles/note/`.
- **GUI:** port the V2 PyQt app later; it is not part of this plan's milestones.

## Milestones

| # | Deliverable | Done when |
|---|---|---|
| M0 | Package skeleton, `db.py` schema, `text.py`, bootstrap import of V2 and V3 text and name maps | Both corpora in `documents`/`chunks`; duplicates found by SHA-256 |
| M1 | Vocabulary: harvest → normalize → acronyms → cluster → hierarchy | The PEMFC variants collapse to one concept; no labels of ≤2 chars; active-concept count reported |
| M2 | Profiles, mined definitions, Wikipedia fallback and merge | ≥70% of active concepts have a mined definition (spot-check 30 by hand) |
| M3 | Chunk tagger, rollup, review queue, evaluation harness | Thresholds on the article hold-out (below) are met |
| M4 | FTS5 search, recommendations, Obsidian export | Concept and book notes render in Obsidian with working links |
| M5 | Lazy per-page re-extraction for books as batches return (mostly moot: all PDFs were extracted page by page in M0); ISBN extraction (Open Library lookup optional) | Book chunks carry page spans |

## Verification

- **Unit tests (pytest):**
  - harvest on fixtures, including the spaced "a b s t r a c t" case and one-line `;`-separated keywords;
  - normalize/cluster: the PEMFC set and the `model predictive control (mpc)` case;
  - Schwartz–Hearst pairs;
  - rollup is not affected by length (a book duplicated 2× gets the same score).
- **Article hold-out test (free labels):**
  - hide the author keywords of a random 20% of articles, build profiles from the other 80%, tag the hidden articles from their text, and measure precision@5 and recall@10 against their real keywords (mapped to concepts);
  - use it to tune α, β, τ and k;
  - initial target: P@5 ≥ 0.4.
- **Book check:** `StudyApp_V2_May18_2024/prompts/fuel-cell-books-hash-to-title.tsv` lists 830 books with hand-assigned categories (`fuel-cell + control`, …). Check that the fuel-cell, PEMFC and control concepts rank in each book's top 10 (recall), and that a sample of non-fuel-cell V2 books doesn't get them (false positives).
- **Manual spot-check:** 20 random books (half in the article fields, half outside) to confirm that Wikipedia concepts cover the books outside them.
- **End to end:** `scripts\run_pipeline.bat +eval +evalbooks` (add → vocab → profiles → tag → related → fts → define → export → prompts, then both evaluations), then open `notes/` in Obsidian.

## Code worth porting (rather than rewriting)
- V3 `src/modules/word_freq.py:24` `tokenize` (the cleanest tokenizer) and the V2 `banned_word` list (`src/modules/word_freq.py:71`).
- V3 `src/db.py` schema and `build_state` fingerprints; V3 `ingest.py` purge-on-content-change logic.
- V3 `src/modules/extract_text.py` DOI detection, including `NON_ARTICLE_DOI_PREFIXES`.
- V2 `src/modules/word_freq.py` `_api_get` / `fetch_article` (rate-limited MediaWiki client), plus `deduplicate_topic_files`.
- V2 `src/modules/catalog.py:152-178` `classify` / `detect_language` (domain and language facets), and the `book_user_meta` split between machine data and owner-entered data.
- V2 `src/modules/tf_idf.py:24` sparse similarity product.

## Open questions

- Whether to read `articles/note/*.md` (hand-written notes that cite PDFs by file name) as extra signal, or only as link targets in the Obsidian export.
- Open Library ISBN lookup (M5): optional, needs network access.
- Decided: the tagger thresholds were set by the M3 hold-out grid (`Params` in `index/tagger.py`: α 0.5, β 4.0, τ 0.15, k 8), and the review bands are each kind's p75–p90 of inferred scores (`index/review.py`, calibrated 2026-12-05).
