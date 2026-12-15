# Learned DOIs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A paper the owner downloads from the acquisition list leaves it, even when its PDF prints no DOI on
page 1. The DOI is learned from a cached Crossref title, or set by the owner with `meta --doi`.

**Architecture:** A new owner-or-learned DOI table `doc_doi` (schema v18) is the record. The effective DOI
(owner > page 1 > Crossref title) is copied into `documents.doi`, so the nine readers of that column need no
change. Ingest re-applies it after every re-extraction. A matcher in the new module `corpus/doi_match.py` runs
at the end of `studyapp crossref`. `meta --doi` writes owner rows. The acquisitions report lists what was learned.

**Tech Stack:** Python 3, sqlite3, pytest, pymupdf (test PDFs only).

**Spec:** [docs/superpowers/specs/2026-12-14-learned-doi-design.md](../specs/2026-12-14-learned-doi-design.md)

## Global Constraints

- Schema change only through a new `SCHEMA_V18` in `studyapp/db.py`; `SCHEMA_VERSION = 18`.
- Owner rows (`source = 'owner'`) are never written by ingest or the matcher.
- The matcher writes only `crossref-title` rows, only for documents with no `doc_doi` row and `documents.doi IS NULL`.
- `doc_doi.doi` is stored lowercase; NULL only in owner rows.
- Precedence of the effective DOI: owner row (its DOI, or NULL) > page-1 DOI > crossref-title row.
- Kind: any DOI (page-1 or effective) makes an `articles/` document an article; removing a DOI never makes one a book.
- Match limits: title block of 1–4 consecutive non-empty lines within the first 40 non-empty lines of page 1.
- The matcher runs with `--offline` too, and makes no network request.
- Read-only commands opened on a v17 DB treat `doc_doi` as empty.
- Commit on branch `feature/learned-doi`; commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `scripts/run_pipeline.bat` keeps CRLF line endings.
- Run tests with `conda activate StudyAppV4` (or `conda run -n StudyAppV4 pytest …`).

## Review Focus

1. **Accented author names** (Wächter, Schölkopf): `[a-z0-9]` word splitting turns `wächter` into `w chter`. The
   normalization must fold accents (NFKD, drop combining marks) so that `Wächter` and `Wachter` both match. Test in Task 2.
2. **Crossref titles with markup** (`<i>E. coli</i>`, `<scp>`, MathML): tags must be stripped before
   normalizing, or the title never matches the PDF. Test in Task 2.
3. **A pasted DOI URL** (`https://doi.org/10.1023/A:1010933404324`, `doi:10.…`): `meta --doi` should accept it
   and store the bare DOI, lowercase. Test in Task 3.
4. **The matcher run twice**: the second run learns nothing, and prints nothing per document. Test in Task 2.
5. **PDF ligatures and capitals in the title block** (`EFFICIENT`, `eﬃcient`): NFKC and lowercasing match them. Test in Task 2.

---

## File Structure

- Create `studyapp/corpus/doi_match.py`: the effective-DOI rule, the matcher, owner DOI changes, and listing
  learned rows. One responsibility: DOIs that don't come from page 1.
- Modify `studyapp/db.py`: `SCHEMA_V18`.
- Modify `studyapp/ingest/pdf.py:345-349`: effective DOI and kind.
- Modify `studyapp/prep/dedupe.py:113,171`: compare DOIs without case.
- Modify `studyapp/cli.py`: `cmd_crossref` runs the matcher; `cmd_meta` gets `--doi`; `cmd_acquisitions` prints a count line.
- Modify `studyapp/use/export_reports.py`: header count and the "DOIs learned" section.
- Tests: create `tests/test_doi_match.py`; extend `tests/test_prep.py` and `tests/test_acquisitions.py`.
- Docs: `docs/usage.md`, `docs/architecture.md`, `docs/findings.md`, `CLAUDE.md`, `scripts/run_pipeline.bat`.

---

### Task 1: `doc_doi` table, effective DOI, and ingest keeps it

**Files:**
- Modify: `studyapp/db.py` (add `SCHEMA_V18` after `SCHEMA_V17`, append to `MIGRATIONS`, `SCHEMA_VERSION = 18`)
- Create: `studyapp/corpus/doi_match.py`
- Modify: `studyapp/ingest/pdf.py:345-349`
- Test: `tests/test_doi_match.py`

**Interfaces:**
- Produces:
  - `DoiRow = tuple[str | None, str]`, i.e. `(doi, source)`.
  - `doi_rows(conn) -> dict[str, DoiRow]`: all `doc_doi` rows by `doc_id`, `{}` when the table doesn't exist (v17 read-only DB).
  - `effective_doi(page1: str | None, row: DoiRow | None) -> str | None`.

- [ ] **Step 1: Write the failing tests** in `tests/test_doi_match.py`. Reuse `_make_pdf`, `_put`, `_words`, `DOI`, `_ingest`
  from `test_pdf` (as `test_prep.py` does). Module-level helpers `doi_of(sha)` and `kind_of(sha)` read `documents`
  (they take the connection from a fixture or as a first argument, the implementer's choice).

```python
def test_schema_v18_has_doc_doi(v4):
    assert v4.execute("PRAGMA user_version").fetchone()[0] == 18
    v4.execute("INSERT INTO doc_doi VALUES ('x', NULL, 'owner', NULL, 'now')")
    with pytest.raises(sqlite3.IntegrityError):
        v4.execute("INSERT INTO doc_doi VALUES ('y', NULL, 'crossref-title', NULL, 'now')")

@pytest.mark.parametrize("page1, row, expected", [
    ("10.1/page", None, "10.1/page"),
    (None, ("10.1/learned", "crossref-title"), "10.1/learned"),
    ("10.1/page", ("10.1/learned", "crossref-title"), "10.1/page"),   # page 1 beats a match
    ("10.1/page", ("10.1/mine", "owner"), "10.1/mine"),               # the owner beats page 1
    ("10.1/page", (None, "owner"), None),                             # owner "none"
])
def test_effective_doi_precedence(page1, row, expected):
    assert effective_doi(page1, row) == expected

def test_reingest_keeps_learned_and_owner_dois(v4, source_paths):
    no_doi, _ = _put(source_paths.articles_dir, _make_pdf([_words("plain", 500)]))
    with_doi, _ = _put(source_paths.articles_dir, _make_pdf([f"doi:{DOI} " + _words("alpha", 500)]))
    _ingest(v4, source_paths)
    v4.execute("INSERT INTO doc_doi VALUES (?, '10.1023/a:1', 'crossref-title', 'T', 'now')", (no_doi,))
    v4.execute("INSERT INTO doc_doi VALUES (?, NULL, 'owner', NULL, 'now')", (with_doi,))
    v4.commit()
    _ingest(v4, source_paths, force=True)
    assert doi_of(no_doi) == "10.1023/a:1"
    assert doi_of(with_doi) is None and kind_of(with_doi) == "article"

def test_a_doi_from_any_source_makes_a_long_file_an_article(v4, source_paths, monkeypatch):
    monkeypatch.setattr("studyapp.ingest.identity.BOOK_MIN_PAGES", 2)
    sha, _ = _put(source_paths.articles_dir, _make_pdf([_words("one", 300), _words("two", 300)]))
    _ingest(v4, source_paths)
    assert kind_of(sha) == "book"
    v4.execute("INSERT INTO doc_doi VALUES (?, '10.1/mine', 'owner', NULL, 'now')", (sha,)); v4.commit()
    _ingest(v4, source_paths, force=True)
    assert (kind_of(sha), doi_of(sha)) == ("article", "10.1/mine")
```

- [ ] **Step 2: Run and see them fail**

Run: `pytest tests/test_doi_match.py -v`
Expected: FAIL. `ImportError` for `studyapp.corpus.doi_match`, and `user_version` is 17.

- [ ] **Step 3: Implement**
  - `SCHEMA_V18` is the `CREATE TABLE doc_doi` from the spec, word for word, with its comment.
  - In `doi_match.py`, `doi_rows` catches `sqlite3.OperationalError` ("no such table") and returns `{}`.
  - In `ingest_pdfs`, load `rows = doi_rows(conn)` once before the results loop. Then, per document:
    `page1 = find_article_doi(...)`, `doi = effective_doi(page1, rows.get(ex.doc_id))`,
    `kind = provisional_kind(page1 or doi, len(ex.pages))` for articles, and `meta["doi"] = doi`.

- [ ] **Step 4: Run the tests and the existing ingest tests**

Run: `pytest tests/test_doi_match.py tests/test_pdf.py tests/test_prep.py -v`
Expected: PASS

- [ ] **Step 5: Commit**: `git commit -m "Learned DOIs: doc_doi table; ingest keeps learned and owner DOIs"`

---

### Task 2: The matcher, run by `studyapp crossref`

**Files:**
- Modify: `studyapp/corpus/doi_match.py`
- Modify: `studyapp/cli.py` (`cmd_crossref`, lines 825-846)
- Test: `tests/test_doi_match.py`

**Interfaces:**
- Consumes: `doi_rows`, `effective_doi` (Task 1); `BOOK_TYPES` from `studyapp.use.acquisitions`.
- Produces:
  - `norm(text: str) -> str`: strip `<…>` tags, NFKC, then NFKD and drop combining marks, lowercase, words of `[a-z0-9]+` joined by single spaces.
  - `@dataclass Learned(doc_id: str, doi: str, title: str | None, crossref_title: str)`, where `title` is the library document's title.
  - `@dataclass MatchResult(learned: list[Learned], ambiguous: list[str])`; `ambiguous` holds doc_ids.
  - `learn_dois(conn) -> MatchResult`: writes and commits per document.
  - Constants `HEAD_LINES = 40`, `BLOCK_LINES = 4`, `NOT_ARTICLE_TYPES = BOOK_TYPES | {"book-chapter"}`.

- [ ] **Step 1: Write the failing tests.** The fixture `lib` inserts rows directly: `documents`, a `pages` row (page_no 1) and
  `crossref_works` rows (`found = 1`; `authors` is a JSON list of `"Family, Given"`).
  - `RF_DOC`: a DOI-less article with page 1 = `PAGE`.
  - `OTHER_DOC`: a DOI-less article whose page is unrelated.
  - A record `(RF, "Random Forests", ["Breiman, Leo"], 'journal-article')`.
  - Helpers: `set_page(doc, text)`, `add_doc(doc, page)`, `add_record(doi, title, authors)`, `remove_record(doi)`.
  - `lib_paths` is the same, with `V4_DB` pointing at the file for the CLI test.

```python
RF = "10.1023/a:1010933404324"
PAGE = "Machine Learning, 45, 5–32, 2001\nc 2001 Kluwer\nRandom\nForests\nLEO BREIMAN\nStatistics Department"

def test_learns_a_title_split_over_two_lines_with_the_author(lib):
    r = learn_dois(lib)
    assert [(x.doc_id, x.doi, x.crossref_title) for x in r.learned] == [(RF_DOC, RF, "Random Forests")]
    assert doi_of(RF_DOC) == RF
    assert lib.execute("SELECT source, evidence FROM doc_doi WHERE doc_id = ?", (RF_DOC,)).fetchone() == ("crossref-title", "Random Forests")

@pytest.mark.parametrize("page, case", [
    (PAGE.replace("LEO BREIMAN", "LEO SMITH"), "author missing"),
    (PAGE.replace("Random\nForests", "Random Forests and more"), "title only part of a line"),
    ("\n".join(f"line {i}" for i in range(40)) + "\n" + PAGE, "past line 40"),
])
def test_no_match(lib, page, case):
    set_page(RF_DOC, page)
    assert learn_dois(lib).learned == []

def test_books_records_and_documents_with_a_doi_or_owner_row_are_skipped(lib):
    lib.execute("UPDATE crossref_works SET type = 'book' WHERE doi = ?", (RF,))
    assert learn_dois(lib).learned == []
    lib.execute("UPDATE crossref_works SET type = 'journal-article' WHERE doi = ?", (RF,))
    lib.execute("INSERT INTO doc_doi VALUES (?, NULL, 'owner', NULL, 'now')", (RF_DOC,))   # owner said none
    lib.execute("UPDATE documents SET doi = '10.1/page' WHERE doc_id = ?", (OTHER_DOC,))   # same page, a page-1 DOI
    assert learn_dois(lib).learned == [] and doi_of(OTHER_DOC) == "10.1/page"

def test_two_dois_for_one_document_is_ambiguous_one_doi_for_two_documents_applies_to_both(lib):
    # a second record "Random Forests" by Breiman under another DOI -> RF_DOC ambiguous, nothing written
    add_record("10.1/rf2", "Random Forests", ["Breiman, Leo"])
    r = learn_dois(lib)
    assert r.ambiguous == [RF_DOC] and r.learned == [] and doi_of(RF_DOC) is None
    # after removing it: a second document with the same page 1 -> both get RF
    remove_record("10.1/rf2"); add_doc(COPY_DOC, page=PAGE)
    assert sorted(x.doc_id for x in learn_dois(lib).learned) == sorted([RF_DOC, COPY_DOC])

def test_second_run_learns_nothing(lib):
    learn_dois(lib)
    assert learn_dois(lib).learned == []

def test_accents_ligatures_caps_and_markup(lib):
    # record title "<i>Efficient</i> heuristic", author "Wächter, Andreas";
    # page 1: "EFFICIENT\nHEURISTIC\nA. Wächter" and a variant with "eﬃcient" -> both match
    assert norm("<i>Eﬃcient</i> Wächter") == "efficient wachter"

def test_cli_crossref_offline_still_learns(lib_paths, monkeypatch, capsys):
    monkeypatch.setattr(crossref, "client", lambda **kw: pytest.fail("no client when offline"))
    assert cli.main(["crossref", "--offline"]) == 0
    out = capsys.readouterr().out
    assert "Random Forests" in out and RF in out and "1 DOI learned" in out
```

- [ ] **Step 2: Run and see them fail**

Run: `pytest tests/test_doi_match.py -v -k "learn or match or ambiguous or accents or offline or skipped"`
Expected: FAIL with `ImportError` (`learn_dois`).

- [ ] **Step 3: Implement `learn_dois`**
  - **Documents:** `kind = 'article' AND text_status = 'ok' AND doi IS NULL AND doc_id NOT IN (SELECT doc_id FROM doc_doi)`.
  - **Records:** `found = 1`; type not in `NOT_ARTICLE_TYPES`; `norm(title)` has ≥ 2 words; a first author;
    DOI not in `SELECT lower(doi) FROM documents WHERE doi IS NOT NULL`. Index them in a dict `norm(title) -> [(doi, surname, title)]`.
  - **Surname:** `norm(authors[0].split(",")[0]).split()[-1]`.
  - **Per document:** take the first `HEAD_LINES` non-empty normalized lines of page 1. Every block of 1..`BLOCK_LINES` consecutive
    lines, joined by a space, is looked up in the dict. A hit counts when the surname is in `set(norm(page1).split())`.
    One distinct DOI → write it; more than one → `ambiguous`.
  - **Write:** `INSERT INTO doc_doi(doc_id, doi, 'crossref-title', crossref title, now)` and `UPDATE documents SET doi = ?`, then commit.
  - **`cmd_crossref`:** the `--offline` early return now skips only the lookup. Both paths call `learn_dois`, print one line per
    learned DOI (`  learned: <doc title[:80]> -> <doi>`), then `N DOI(s) learned from Crossref titles` and, when
    there are any, `M ambiguous (left alone)`. The connection for the offline path is `db.connect` (the stage is locked).

- [ ] **Step 4: Run the tests**

Run: `pytest tests/test_doi_match.py tests/test_acquisitions.py -v`
Expected: PASS. `test_cli_crossref_offline_asks_nothing` in test_acquisitions.py still passes.

- [ ] **Step 5: Commit**: `git commit -m "Learned DOIs: match DOI-less articles to cached Crossref titles"`

---

### Task 3: `studyapp meta <doc> --doi DOI|none|reset`

**Files:**
- Modify: `studyapp/corpus/doi_match.py`
- Modify: `studyapp/cli.py` (`cmd_meta` at 588-612; the `meta` parser at 1426-1431)
- Test: `tests/test_doi_match.py`

**Interfaces:**
- Consumes: `effective_doi`, `doi_rows` (Task 1); `DOI_RE`, `clean_doi`, `find_article_doi` from `studyapp.ingest.identity`.
- Produces:
  - `parse_doi(value: str) -> str`: accepts a bare DOI, `doi:…`, or `http(s)://(dx.)doi.org/…`; returns it cleaned and lowercase; raises `ValueError` otherwise.
  - `@dataclass OwnerDoi(doi: str | None, made_article: bool, others: list[str])`.
  - `set_owner_doi(conn, doc_id: str, value: str) -> OwnerDoi`, where `value` is a DOI, `"none"` or `"reset"`. It commits.
  - `doi_source(conn, doc_id: str) -> str`: `"page 1"`, `"learned from Crossref title"`, `"set by you"`, or `""` when there is no DOI.

- [ ] **Step 1: Write the failing tests**

```python
def test_owner_doi_set_none_and_reset(v4, source_paths):
    # sha: ingested article with page-1 DOI (test_pdf.DOI)
    r = set_owner_doi(v4, sha, "https://doi.org/10.1023/A:1010933404324")
    assert (r.doi, doi_of(sha), doi_source(v4, sha)) == ("10.1023/a:1010933404324",) * 2 + ("set by you",)
    assert set_owner_doi(v4, sha, "none").doi is None and doi_of(sha) is None
    assert doi_rows(v4)[sha] == (None, "owner")
    set_owner_doi(v4, sha, "reset")
    assert doi_of(sha) == DOI and sha not in doi_rows(v4) and doi_source(v4, sha) == "page 1"

def test_owner_doi_warns_about_another_holder_and_refuses_junk(v4, source_paths):
    # two documents; giving b the page-1 DOI of a
    assert set_owner_doi(v4, b, DOI.upper()).others == [a]
    with pytest.raises(ValueError):
        parse_doi("not a doi")

def test_owner_doi_makes_an_articles_folder_book_an_article_but_none_never_makes_a_book(v4, source_paths, monkeypatch):
    # with BOOK_MIN_PAGES = 2: a 2-page articles/ file with no DOI is a book
    assert set_owner_doi(v4, sha, "10.1/x").made_article and kind_of(sha) == "article"
    set_owner_doi(v4, sha, "none")
    assert kind_of(sha) == "article"
    # a books/ document (source_path 'books/...') stays a book: made_article False

def test_cli_meta_doi(v4, source_paths, monkeypatch, capsys):
    assert cli.main(["meta", sha[:12], "--doi", "10.1/x"]) == 0
    assert "doi: 10.1/x (set by you)" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="not a DOI"):
        cli.main(["meta", sha[:12], "--doi", "junk"])
    assert doi_of(sha) == "10.1/x"                                  # nothing written
```

- [ ] **Step 2: Run and see them fail**

Run: `pytest tests/test_doi_match.py -v -k "owner or meta"`
Expected: FAIL with `ImportError` (`set_owner_doi`).

- [ ] **Step 3: Implement**
  - **`set_owner_doi`, with a DOI:** upsert the owner row; `UPDATE documents SET doi`; when
    `kind = 'book' AND source_path LIKE 'articles/%'`, set `kind = 'article'` and `made_article = True`.
    `others` = doc_ids with `lower(doi) = new` other than this one.
  - **`"none"`:** owner row with NULL; `documents.doi = NULL`; kind unchanged.
  - **`"reset"`:** delete the row; `documents.doi = find_article_doi(page 1 text from pages)`, or None when there are no pages.
  - **`cmd_meta`:**
    - `--doi` is applied before the existing `user_meta` block; a `ValueError` becomes `SystemExit("not a DOI: …")`.
    - Then print `  warning: <other[:12]> already has this DOI (a second copy?)` per `other`, and
      `  now an article (was filed as a book)` when `made_article`.
    - Always print `  doi: <doi> (<source>)`, `  doi: none (set by you)` for an owner NULL, or `  doi: -`.
    - Parser help: `--doi`, "a DOI the PDF doesn't show (kept across re-extraction); none: this document has no
      DOI, or undo a wrong match; reset: back to page 1's".

- [ ] **Step 4: Run the tests**

Run: `pytest tests/test_doi_match.py tests/test_cli.py -v`
Expected: PASS

- [ ] **Step 5: Commit**: `git commit -m "Learned DOIs: meta --doi sets, clears or resets a document's DOI"`

---

### Task 4: Dedupe and sweep compare DOIs without case

**Files:**
- Modify: `studyapp/prep/dedupe.py:113` (`WHERE lower(doi) = lower(?)`) and `:171` (`SELECT lower(doi), … GROUP BY lower(doi)`)
- Test: `tests/test_prep.py`

- [ ] **Step 1: Write the failing test**

```python
def test_dedupe_and_sweep_ignore_doi_case(v4, source_paths, library):
    folder = library["folder"]
    (folder / "shouty doi.pdf").write_bytes(_make_pdf([f"doi:{DOI.upper()} " + _words("loud", 500)]))
    assert _decisions(dedupe(v4, folder, "articles")) == {"shouty doi.pdf": ("doi", library["a"])}

def test_sweep_groups_dois_differing_in_case(v4, source_paths, library):
    sha, _ = _put(library["folder"], _make_pdf([f"doi:{DOI.upper()} " + _words("loud", 500)]))
    ingest_pdfs(v4, source_paths, [library["folder"]], "articles", jobs=1)
    groups = {g.tier: g for g in sweep(v4)}
    assert sorted([groups["doi"].keeper, *groups["doi"].others]) == sorted([library["a"], sha])
```

(If the uppercase DOI also triggers the text-fuzzy tier, use different filler words; the assertion is about the `doi` tier.)

- [ ] **Step 2: Run and see them fail**: `pytest tests/test_prep.py -v -k case`. Expected: FAIL (no `doi` decision; no `doi` group).
- [ ] **Step 3: Implement** the two SQL changes.
- [ ] **Step 4: Run**: `pytest tests/test_prep.py -v`. Expected: PASS.
- [ ] **Step 5: Commit**: `git commit -m "Dedupe and sweep: compare DOIs without case"`

---

### Task 5: "DOIs learned" in the report and in `studyapp acquisitions`

**Files:**
- Modify: `studyapp/corpus/doi_match.py`
- Modify: `studyapp/use/export_reports.py` (`_acquisitions_note` at 94, its call at 240)
- Modify: `studyapp/cli.py` (`cmd_acquisitions`, end of the terminal output)
- Test: `tests/test_acquisitions.py`

**Interfaces:**
- Consumes: `learn_dois`, `set_owner_doi` (Tasks 2–3) to build the test state.
- Produces:
  - `@dataclass DoiRecord(doc_id: str, doi: str | None, source: str, evidence: str | None, at: str)`.
  - `doi_records(conn) -> list[DoiRecord]`: every `doc_doi` row, newest first; `[]` on a v17 DB.

- [ ] **Step 1: Write the failing tests** (in `tests/test_acquisitions.py`, using the `library` fixture: add a DOI-less
  article whose page 1 carries the Crossref title of `EDGEPAPER`, and cache a record for it)

```python
def test_a_learned_doi_leaves_the_list_and_is_listed_as_learned(library, tmp_path):
    learn_dois(library)
    assert EDGEPAPER not in {a.doi for a in acquisitions(library, min_citers=3)}
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "## DOIs learned" in text and "https://doi.org/10.1/edge" in text
    assert "--doi none" in text                                     # how to undo
    assert "1 DOI learned from Crossref titles" in text            # header line

def test_owner_dois_are_listed_apart(library, tmp_path):
    set_owner_doi(library, "d0" * 32, "10.1/mine")
    ... export; assert "DOIs you set" in text and "10.1/mine" in text

def test_cli_acquisitions_counts_learned_dois(library, source_paths, monkeypatch, capsys):
    learn_dois(library)
    assert cli.main(["acquisitions", "--min", "3"]) == 0
    assert "1 DOI learned from Crossref titles" in capsys.readouterr().out

def test_doi_records_on_a_v17_db_is_empty(tmp_path):
    conn = sqlite3.connect(tmp_path / "old.db")                    # no doc_doi table
    assert doi_records(conn) == [] and doi_rows(conn) == {}
```

- [ ] **Step 2: Run and see them fail**: `pytest tests/test_acquisitions.py -v -k "learned or owner_dois or v17"`. Expected: FAIL.
- [ ] **Step 3: Implement**
  - `_acquisitions_note(items, min_citers, concept_link, doc_link, records: list[DoiRecord])`.
  - Append `· N DOI(s) learned from Crossref titles` to the header line when N > 0.
  - Closing section `## DOIs learned`:
    - first a line `Matched by title and first author (\`studyapp crossref\`). If one is wrong: \`studyapp meta <hash> --doi none\`.`;
    - then one line per crossref-title record: `- <doc_link(doc_id)> → [doi](https://doi.org/doi) · matched "<evidence>" · <at[:10]>`;
    - then `### DOIs you set`, with owner rows in the same form (`none` for NULL), only when there are any.
  - Omit the whole section when there are no records.
  - `cmd_acquisitions` (terminal, not CSV) prints a last line `N DOI(s) learned from Crossref titles (listed in the report)` when N > 0.

- [ ] **Step 4: Run**: `pytest tests/test_acquisitions.py tests/test_doi_match.py -v`. Expected: PASS.
- [ ] **Step 5: Commit**: `git commit -m "Acquisitions report: list the DOIs learned and set"`

---

### Task 6: Docs, pipeline text, full run

**Files:** `docs/usage.md`, `docs/architecture.md`, `docs/findings.md`, `CLAUDE.md`, `scripts/run_pipeline.bat`

- [ ] **Step 1: Update the docs**
  - `usage.md`: `meta` line and options (`--doi DOI|none|reset`, with an example: *Attention Is All You Need*,
    `10.48550/arxiv.1706.03762`); under `crossref`: it then learns DOIs of downloaded papers, offline too.
  - `architecture.md`: `doc_doi` and the precedence.
  - `findings.md`, DOI section:
    - Kluwer and other pre-2005 papers print no DOI;
    - Science Advances prints it on the last pages;
    - a document can cite its own DOI (Plastics counted itself among its citers);
    - whole-line title matching vs substring (10 false matches vs 0 on 125 articles);
    - title matching on books gives wrong DOIs.
  - `CLAUDE.md`:
    - a status row "learned DOIs";
    - schema "It is at v18";
    - the owner-data convention lists owner DOIs (`doc_doi` source `owner`).
- [ ] **Step 2: Pipeline text.** In `run_pipeline.bat`, the `RUN_CROSSREF` comment and the `crossref` help line say "…, then
  learns the DOIs of papers you downloaded (offline too)". Edit with a tool that keeps CRLF, and check with
  `file scripts/run_pipeline.bat` (expect "CRLF").
- [ ] **Step 3: Full test run**: `pytest`. Expected: all pass (209+ tests; `sources` tests skip without data).
- [ ] **Step 4: Commit**: `git commit -m "Learned DOIs: docs and pipeline text"`
- [ ] **Step 5: On the real library, only with the owner's OK** (it writes to the DB):
  `studyapp crossref --offline`, then `studyapp acquisitions --top 15`. Expect 3 DOIs learned (Random Forests,
  Differential Evolution, Plastics), and none of them on the list.
