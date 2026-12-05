# Code review log

Findings from code reviews, what each one would have broken, and how it was resolved.
Newest first. Severity: **important** = a bug introduced by the reviewed change;
**pre-existing** = already there; **nit** = minor.

## 2026-12-04 (2): M3 tagger, rollup, review queue; M2 rerun changes

Reviewed: `studyapp/index/` (tagger, rollup, evaluate, review), the `define` and `vocab`
changes for the second M2 run, CLI. All 8 fixed the same day; tests 155 passed.

| # | Severity | Where | Finding | Resolution |
|---|---|---|---|---|
| 1 | important | `index/tagger.py` `tag_library` | The tagging fingerprint covered only `define`'s fingerprint, and the saved `concept_profiles.npz` wasn't checked against the current concepts. After `studyapp vocab` (but before `define`): already tagged documents were skipped as unchanged with the old lexicon, and `--force` inserted deleted concept ids → `IntegrityError` partway through. | The fingerprint now covers exactly what the tagger reads: the vocab and vectors fingerprints, a content digest of the profiles (`profiles.digest`), and the parameters. Re-mining definitions alone no longer retags. `tag` refuses to run (`StaleProfiles`) when `define` predates the vocabulary or index (`define.profiles_current`). |
| 2 | important | `index/tagger.py`, `index/review.py` | A Wikipedia concept the owner set to `rejected` kept its profile row, so it was still tagged and shown by `studyapp tags`. | Profile rows are restricted to active concepts when loaded (`profiles.restrict`), as are the Wikipedia set and the broader links. `tags_of` hides non-active concepts immediately, before any retag. |
| 3 | important | `index/tagger.py` `Lexicon.count` | The "written as an acronym" check needed ≥2 capitals, so `H2`, `3D`, `5G` never counted as label hits. | `_as_acronym`: every letter a capital, with a plural `s` allowed (`PEMFCs`). |
| 4 | pre-existing | `vocab/define.py` | The `definitions` fingerprint was committed before `concept_profiles.npz` was written, so an interrupted run could be remembered as done with stale profiles on disk. | Profiles are saved first, then the fingerprint is recorded. |
| 5 | nit | `index/tagger.py` `signals` | Each chunk's signals were cut to 40 using the *default* α/β, so the evaluation grid's other α values never saw candidates they would rank higher. | Pruning no longer depends on the parameters: every label hit is kept, then the closest profiles fill the rest. |
| 6 | nit | `index/rollup.py` | A broader concept tagged only by inheritance copied its narrower concept's coverage and chunk count, so `studyapp tags` showed "40% of chunks" for a concept no chunk carried. | Inherited-only tags have coverage `NULL` and 0 chunks, and are shown as "via narrower". "Where it starts" is kept. |
| 7 | nit | `vocab/definitions.py` | The equation filter covered the whole math-operators block, so prose like "below −5 °C … −30 °C" (U+2212) was rejected as an equation. | Only math italics and the Hangul syllables that broken PDF fonts map them to. `DEFINITIONS_VERSION` 3. |
| 8 | nit | `index/tagger.py` `scan` | Every batch was submitted at once; if the writer fell behind, finished signals for up to 1.27 M chunks could pile up in memory. | A bounded window: 4 batches per worker in flight. |

**Lesson:** a stage whose inputs come from several upstream stages must fingerprint
each input it reads, not just its nearest parent. Artifacts outside the database
(`concept_profiles.npz`) that refer to ids inside it are checked against the
database when loaded.

## 2026-12-04 (1): M2 definition scan (`vocab/definitions.py` `scan_library`)

Reviewed at medium effort after progress reporting was switched to `as_completed`. All 4 fixed.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | important | With more than one worker, results arrived in completion order. Scoring cuts tied candidates at 200 per concept with a stable sort, so mined definitions could differ between two runs on the same data. | Results are collected as they finish (for progress) and joined in submission order. A test compares `jobs=1` with `jobs=2`. |
| 2 | important | Same cause: article candidates (documents are ordered articles first) no longer won ties against books. | Fixed by #1. |
| 3 | pre-existing | On a failed batch or Ctrl-C, the error surfaced only after every queued batch had run. | `shutdown(cancel_futures=True)` before re-raising. |
| 4 | pre-existing | `jobs=1` left a read connection to the DB open. | Closed in `finally`. |

**Related finding the same day (not from the review):** a regex in `clean_page_text` with
nested repetition (`(?:Author year;)+`) backtracked exponentially on long author-year
citation lists in books. It took 1.1 s on a 2,000-character page, and a full-library
scan hung. Rewritten without nesting (<1 ms); a regression test keeps dense citation
pages under 0.5 s.
