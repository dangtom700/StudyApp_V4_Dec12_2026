# Flashcards: Anki cards from the library's own definitions (design, 2026-12-13)

Fifth of the six features agreed on 2026-12-13 (after coverage, acquisitions, trends and the reading queue). The
aim is to learn the field: cards for the concepts the library is about, with definitions taken from the owner's
own books and articles.

## Decisions (owner)

- **Concepts:** only the active concepts learned from article keywords (2,732). No candidate concepts (29,757)
  and no concepts from Wikipedia topics (1,957).
- **Only definitions from the library.** The 850 concepts with no mined definition are skipped for now: 211
  whose primary definition is Wikipedia's, and 639 with none.
- **A text file in `data/`** that Anki imports (File → Import), not an `.apkg` (a new dependency) or AnkiConnect
  (writes into a running Anki).

## Design (approved)

- **Which concepts:**
  - Every active article concept with a mined definition scoring ≥ `define.WEAK_MINED` (0.2), the coverage
    report's "good". A manual definition also counts. That's about 1,730 concepts.
  - Concepts the owner ticked `[-]` in the reading queue are left out, including ticks in the note not yet
    stored by `reports` (added after review: an imported card can't be taken back by importing again). Known and open both get cards, tagged
    `known` / `open`.
- **Definition card:**
  - Front: the concept's label as the vault shows it.
  - Back: the definition, its source (document title, page), and "read more": the reading queue's best book
    (`queue.best_book`) with its pages.
  - Uses the manual definition when there is one, else the best mined one.
- **Acronym card:** front the acronym (e.g. MPC), back the concept's name, for each acronym label of a concept
  that has a card. Tagged `acronym`.
- **File:** `data/anki.txt`, Anki's text import:
  - header lines `#separator:tab`, `#html:true`, `#notetype:Basic`, `#deck:StudyApp`, `#guid column:1`,
    `#tags column:4`, `#if matches:update current` (added after review: otherwise Anki uses the last import's
    choice, and "keep both" would duplicate every card);
  - guids built from concept ids (`studyapp-c<id>`, `studyapp-a<id>-<acronym>`), so a re-import updates the
    cards and keeps their review history;
  - fields are HTML-escaped, with no tabs or newlines.
- **Command:** `studyapp flashcards [--out FILE]`. It reads the DB only, so it isn't locked, and it isn't a
  pipeline stage: the owner runs it when they want fresh cards, then imports.

## Not in this feature

Cards for the skipped concepts (Wikipedia leads, passages); a reverse card (definition → concept); cloze cards.
