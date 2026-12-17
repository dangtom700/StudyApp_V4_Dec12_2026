# Retracted papers: kept out of the library

Branch `feature/retractions`.

## Why

The owner wants retracted work kept out of the DB from the very start of the pipeline, so it never feeds the
vocabulary, definitions, tags, recommendations, the vault or the acquisition list. The owner expects little
effect on the definitions at this scale; the point is a library free of retracted work.

State on 2026-12-17 (read-only check):

- **11 articles in the DB**: 5 retracted papers (download name `RETRACTED--…`; only one has a text stamp, the
  page watermark `RETRACTED`) and 6 retraction notices (`Retraction-notice-to--…`). Each notice carries the
  DOI of the paper it retracts (the bracketed citation on page 1); one has a cut DOI (`10.1016/j.rser.20`).
- **10 retracted papers on the acquisition list** (Crossref titles `RETRACTED:` / `RETRACTED ARTICLE:`).
- Crossref returns `updated-by` entries of type `retraction` (sources: the publisher, Retraction Watch) in the
  batch query `corpus/crossref.py` already uses.

## Decisions (owner, 2026-12-17)

- Detect with **both** offline signals (name, title, page-1 stamp) and **Crossref** (when online, cached).
- A retracted download is **deleted**, with its name and DOI recorded first so a re-download is refused.
- Library documents found retracted are **removed automatically**, on every `add`.

## Goals, non-goals, anti-goals

- **Goals:** the 11 leave the library on the next run; a retracted download never reaches `documents`; the
  acquisition list stops suggesting retracted papers.
- **Non-goals:** expressions of concern, corrections, errata (a paper with an erratum stays); dropping
  citations to retracted papers (they record what a citing paper cites); books' retractions beyond the name and
  stamp signals (books rarely carry a DOI).
- **Anti-goals:** deleting a paper that merely mentions retraction ("retracted position", "Retraction Watch").

## Approaches

1. **Gate at the start of `add` (chosen):** a new first step purges the library and screens incoming files
   before dedupe, so the same run's vocab, tag and define already see the clean library.
2. Purge in the `crossref` stage: it already goes online, but it runs near the end of the pipeline, so the
   run's derived stages would still include the retracted papers until the next run.
3. Offline signals only: no network in `add`, but misses unstamped papers and later retractions.

## Design

- **Retracted** = a Crossref update of type `retraction`, `withdrawal` or `removal` (my call), or a
  retraction notice.
- **Offline signals:** the download name, the title or the PDF metadata title starts with `RETRACTED`,
  `Retraction notice` / `Retraction-notice` or `WITHDRAWN`; page 1 starts with `Retraction notice` or
  `RETRACTED`; or a line of page 1–2 is exactly `RETRACTED` (the watermark, case-sensitive).
- **Crossref:** `retraction_checks` caches the answer per DOI. A library DOI is asked again after 90 days, at
  most 2,000 per run (my call). `--offline` asks nothing.
- **`add` step 1, retractions:** library purge, then the incoming screen (name, sha256 or DOI already refused;
  an offline signal; Crossref). The `retractions` row is written before the file is deleted.
- **Removing a library document:** record a `retractions` row per download name, delete the PDF (warn when
  it isn't found, e.g. the book drive is out), `DELETE FROM documents` (the cascade does the rest) and its
  `file_names`. Owner rows without a foreign key are left inert: the doc_id is never reused.
- **Ingest guard:** a `<sha>.pdf` whose stem is in `retractions` is never ingested.
- **Cited papers:** `crossref` also records retraction status; `acquisitions` and `dossier` leave retracted
  DOIs out.
- **`studyapp retracted`** runs the step alone (`--dry-run`, `--offline`, `--force`).

## Left to the builder

Regex details, report wording, the order of the incoming checks.
