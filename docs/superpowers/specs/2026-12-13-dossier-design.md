# Dossier: what has been done on a concept, as quotes to cite (design, 2026-12-13)

Sixth of the six features agreed on 2026-12-13. The owner wants a note to open when writing a synthesis paper:
what researchers have done so far on a concept, at the frontier, as quotes with citations. Finding gaps is the
reading queue's job, not this one's.

## Decisions (owner)

- **Purpose:** synthesis writing. The note gathers quotes from many papers, with citations, to show what
  people have done so far.
- **Local articles only.** No Crossref lookup. The owner gathers more articles when one is missing.
- **Citations are title-based:** title, journal, year and DOI. Authors aren't stored for library articles;
  the first author in the PDF metadata (56 of 60 sampled) was offered and declined.
- **Approach (approved):**
  - `studyapp dossier <concept>` writes one vault note on request, `notes/dossiers/<Concept>.md`.
  - A rerun refreshes it and keeps the owner's text below the marker.
  - It reads the DB only; not locked, not a pipeline stage.
  - Not chosen: dossiers for many concepts in `reports` (thousands nobody asked for), and terminal-only output
    (quotes have to stay at hand while writing).

## Design (approved)

- **Articles:** those with the concept as an author keyword, minus owner-rejected tags; newest first (accepted
  date, else received, else year).
- **Quotes from the abstract:** the contribution sentence ("this study develops…", "we propose…"; else the
  first sentence) and, when there is one, a findings sentence ("results show…", "reduces … by 18%"). Abstracts
  are the authors' summary of their own work; body passages often describe other people's.
- **Settings:** each article goes under its most specific other author keyword (idf over all articles'
  keywords). Only keywords shared by ≥ 3 of the concept's articles become settings, and never the concept's own
  broader or narrower concepts.
  - At most 8 settings, the most articles first, each with its 15 newest articles.
  - The rest go under "Other settings" (15 newest).
- **Citation per quote:** title, journal, year, `doi:` link, and a link to the article's vault note.
- **Header:**
  - the definition: manual, else the best mined (≥ `WEAK_MINED`) with its document and page, else the
    Wikipedia lead with its URL;
  - broader, narrower and related concepts (links);
  - the article count.
- **Most cited by these articles:** the top 15 cited DOIs with how many of the concept's articles cite each.
  - In the library: linked to its note.
  - Otherwise labelled by the cached Crossref title when there is one (already local), else the citing
    reference text, and marked *not in library*: a list for gathering.
- **Background reading:** `queue.best_book` with its pages.
- The original idea's "5 strongest passages per subtopic" became abstract quotes per setting, for the reason
  above.

## Build (native, test-first)

1. `studyapp/use/dossier.py`:
   - `dossier(conn, concept_id, *, per=15, settings=8, cited=15) -> Dossier`;
   - `contribution(abstract) -> (str | None, str | None)`;
   - `write_dossier(conn, d, vault) -> tuple[Path, bool]`, which reuses `export_reports._put` and the
     export's note names for links.
   - Tests: `tests/test_dossier.py`.
2. `cli.py`: `studyapp dossier <concept> [--vault DIR] [--per 15]`. The concept is any label or acronym
   (`find_concept`); unknown → exit 1. Docs: usage, README, architecture, CLAUDE.md.
3. A real run on a few concepts (MPC, PEM fuel cell), read by eye.
