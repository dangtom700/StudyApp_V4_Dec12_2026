# Concept coverage report, and the order of the features after it

## Why

The owner listed ten new outputs that V4's data allows. Their aim is to **grow the library** and to
**learn the field**, so these come first and are built one at a time, in this order:

1. **Concept coverage report**: this document
2. Acquisition list: `missing` × how central the citing concepts are, with titles and venues from
   Crossref, looked up **online and cached** in the DB (like `wiki_pages`), respecting `--offline`
3. Temporal views: concept frequency per year, first appearance, rising and falling
4. Reading queue: stored recommendations, read status, ratings and tag density, combined
5. Flashcards: Anki cards with the definition and the best passages
6. Dossier. Its "where sources diverge" section is renamed to what it shows: *the contexts a concept is
   used in* (clustered by co-occurring concepts), not disagreement

Later round: draft support, comparison matrix, BibTeX (needs authors: the Crossref cache from 2), concept
graph export.

## What the coverage report is

For every active concept: how many books and articles are tagged with it, how many treat it
substantively, how many chunks carry it, and how good its definition is. It is ranked by
**high demand, low supply**, so the top of the list is where a book or a review would help most.

- **Demand**: `concepts.support`, the articles whose authors chose the concept as a keyword.
- **Supply**: substantive books + ½ × substantive articles in which the tagger found it. Its own keyword
  articles are left out, because they are where the demand comes from.
- **Gap**: `log1p(demand) − log1p(supply)`.
- **Substantive** means one of: an author keyword, ≥ 3 tagged chunks, an owner-accepted tag, or
  substantive for a narrower concept (transitively).
- **Flags**: `wiki-only`, `no-definition` (none, or only a mined one scoring below `WEAK_MINED`),
  `no-book`, `few-sources` (≤ 2 substantive documents).
- **Owner verdicts** apply when reading, as on concept pages: a rejected tag removes the document.

## Approaches considered

- **Report command and a separate `reports` stage (chosen).** `studyapp coverage` only reads the DB,
  prints, and has `--flag` and `--csv` options. `studyapp reports` takes the run lock and writes
  `notes/reports/*.md`, running in the pipeline after `prompts`. The later reports (acquisitions, temporal
  views) are added to the same stage.
- **Inside `export`.** Rejected: the export takes 12 minutes, so the reports would only refresh with a
  full export.
- **Flags only, no ranking.** Rejected by the owner in favour of the demand-against-supply ranking.

## Calls made while building (2026-12-13)

- **Supply formula.** A first version counted the keyword articles themselves as supply. That capped the
  gap at a ratio of about 2, so it couldn't tell high demand from low. Leaving them out gave a top of the
  list made of concepts known only from their own keyword articles.
- **Inherited tags.** These became substantive after the real data showed *model* and *observer* at
  the top with 0 of 1,348 and 0 of 52 books. Their tags are almost all inherited (`n_chunks` 0) from
  narrower concepts the books do cover.
- **Wikipedia concepts** (demand 0) appear in the flags and the full table, but never in the "thinnest"
  list.

## Not in this project

Coverage lines on concept notes, Crossref, years.
