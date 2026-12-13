# Flashcards Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `studyapp flashcards` writes `data/anki.txt`: Anki cards for the active article concepts that have a definition from the library.

**Architecture:** A read-only module `studyapp/use/flashcards.py` builds card rows from the DB and writes them in Anki's text-import format. It reuses `export_obsidian._load_concepts` (the vault's labels) and `queue.best_book` (the read-more line). A CLI command wraps it.

**Tech Stack:** Python 3.12, SQLite, pytest; no new dependency.

**Spec:** `docs/superpowers/specs/2026-12-13-flashcards-design.md`

## Global Constraints

- Concepts: `source = 'article' AND status = 'active'` only. Each needs a manual definition, or a mined one with score ≥ `studyapp.vocab.define.WEAK_MINED` (0.2). Concepts in `concept_knowledge` with verdict `skip` are left out.
- File header lines, in this order: `#separator:tab`, `#html:true`, `#notetype:Basic`, `#deck:StudyApp`, `#guid column:1`, `#tags column:4`. Columns: guid, Front, Back, Tags.
- guids: `studyapp-c<concept_id>` (definition card) and `studyapp-a<concept_id>-<ACRONYM>` (acronym card).
- Tags: `studyapp`, plus `known` or `open`, plus `acronym` on acronym cards.
- Opens the DB with `db.connect_readonly`; not in `cli.LOCKED_COMMANDS`; not a pipeline stage. Default output `<repo>/data/anki.txt` (the DB's folder, `load_paths().db.parent`).
- UTF-8, `\n` line ends.

## Review Focus

- A definition containing `<`, `&`, a tab or a newline: the field is HTML-escaped and whitespace-collapsed, so the row keeps 4 columns. Tested in Task 1.
- Two concepts sharing an acronym (PCM): two acronym cards with different guids. Tested in Task 1.
- A concept with both a manual and a mined definition: the manual one is used. Tested in Task 1.
- An output folder that doesn't exist: it is created. Tested in Task 2.
- A DB opened read-only before schema v17 (no `concept_knowledge`): `queue.knowledge` already returns `{}`. Reuse it.

---

### Task 1: Card building and the Anki file

**Files:**
- Create: `studyapp/use/flashcards.py`
- Test: `tests/test_flashcards.py` (fixture style of `tests/test_queue.py`: concepts, labels, documents, chunks, `doc_concepts`, `chunk_concepts`, `concept_definitions`, `concept_knowledge` on the `v4` fixture)

**Interfaces:**
- Consumes: `queue.best_book(conn, concept_id) -> Source | None`, `queue.knowledge(conn) -> dict[int, str]`, `export_obsidian._load_concepts(conn)` (`.concept_id`, `.label`), `display.display_title(title, doc_id)`, `define.WEAK_MINED`.
- Produces: `@dataclass Card(guid: str, front: str, back: str, tags: list[str])`; `cards(conn) -> list[Card]` (definition cards by label, then acronym cards by acronym); `write_anki(cards: list[Card], path: Path) -> None`.

- [ ] **Step 1: Write the failing tests**
  - `test_only_active_article_concepts_with_a_library_definition`: guids of definition cards == {MPC, FLOT}. Excluded: a Wikipedia-source concept, a candidate concept, one with only a Wikipedia definition, one with a mined score of 0.1, and one ticked `skip`.
  - `test_back_has_the_definition_its_source_and_the_book`: MPC's back contains the definition, `Predictive Control, p. 12` and `read more: Predictive Control, pp.`. Tags == `["studyapp", "open"]`. A `known` concept is tagged `known`.
  - `test_manual_definition_wins`.
  - `test_acronym_cards`: `studyapp-a<MPC>-MPC` with front `MPC` and back `Model predictive control`; two concepts with the acronym PCM give two cards.
  - `test_file_format`: the first 6 lines equal the header list. Every other line has exactly 3 tabs. A definition with `<b> & \t\n` becomes `&lt;b&gt; &amp;` with no tab or newline in the field.
- [ ] **Step 2: Run** `conda run -n StudyAppV4 python -m pytest -q tests/test_flashcards.py` → fails with `ModuleNotFoundError: studyapp.use.flashcards`.
- [ ] **Step 3: Implement `cards` and `write_anki`.**
  - Back: `definition<br><i>— {source title}, p. {page}</i><br>read more: {book title}, pp. a–b`. Drop the parts that are missing.
  - The label is the vault label from `_load_concepts`; acronyms come from `concept_labels.kind = 'acronym'`, uppercased.
  - `write_anki` creates the parent folder.
- [ ] **Step 4: Run** the same command → 5 passed.
- [ ] **Step 5: Commit** `Flashcards: Anki cards from the library's definitions`.

### Task 2: CLI command, docs, real run

**Files:**
- Modify: `studyapp/cli.py` (`cmd_flashcards`, the parser entry after `queue`)
- Modify: `tests/test_cli.py` (help list: add `["flashcards"]`), `tests/test_flashcards.py`
- Modify: `docs/usage.md` (under "What to learn next"), `README.md` (command table), `docs/architecture.md` (L4 bullet), `CLAUDE.md` (status row)

**Interfaces:**
- Consumes: `cards`, `write_anki` from Task 1.
- Produces: `studyapp flashcards [--out FILE]`, which prints `N cards (D definitions, A acronyms) -> PATH` and a line on how to import.

- [ ] **Step 1: Write the failing test** `test_cli_flashcards`: with `V4_DB` set and `--out tmp/x/anki.txt` (folder missing), exit code 0, the file exists, `"2 definitions"` is in the output, and `"flashcards" not in cli.LOCKED_COMMANDS`.
- [ ] **Step 2: Run it** → fails: invalid choice `flashcards`.
- [ ] **Step 3: Implement `cmd_flashcards`.** Default `--out` = `load_paths().db.parent / "anki.txt"`. Update the docs.
- [ ] **Step 4: Run the full suite** `conda run -n StudyAppV4 python -m pytest -q` → all pass (255 + 6).
- [ ] **Step 5: Real run** `studyapp flashcards`. Expect about 1,730 definition cards and about 500 acronym cards, in seconds to about a minute (`best_book` per concept). Check 5 backs by eye.
- [ ] **Step 6: Commit** `Flashcards: the command, docs and first run`.
