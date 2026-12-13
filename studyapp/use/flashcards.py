"""Flashcards: Anki cards from the library's own definitions (`studyapp flashcards`;
design: docs/superpowers/specs/2026-12-13-flashcards-design.md).

One card per active concept learned from article keywords that has a
definition from the library: a manual one, else the best mined one scoring at
least define.WEAK_MINED. Concepts with only a Wikipedia lead, or none, get no
card (owner, 2026-12-13), nor do concepts ticked "not interested" in the
reading queue. Front: the concept as the vault names it. Back: the definition,
where it was mined (document, page), and the reading queue's book for it.
Each acronym of a carded concept gets a card of its own (MPC -> Model
predictive control).

Written in Anki's text import format (File > Import): tab-separated, with
header lines naming the deck, the note type and the guid column. A guid is
built from the concept id, which never changes, so importing again updates
the cards and keeps their review history. Reads only.
"""
from __future__ import annotations

import html
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from studyapp.use.display import display_title
from studyapp.use.export_obsidian import _load_concepts
from studyapp.use.queue import best_book, knowledge
from studyapp.vocab.define import WEAK_MINED

DECK = "StudyApp"
HEADER = ["#separator:tab", "#html:true", "#notetype:Basic", f"#deck:{DECK}", "#guid column:1", "#tags column:4",
          "#if matches:update current"]       # not the collection's last choice, which may be "keep both"


@dataclass
class Card:
    guid: str
    front: str          # HTML
    back: str           # HTML
    tags: list[str]


def _field(text: str) -> str:
    """Plain text as one HTML field: escaped, on one line, no tab."""
    return html.escape(" ".join(text.split()))


def cards(conn: sqlite3.Connection, ticks: dict[int, str | None] | None = None) -> list[Card]:
    """Definition cards by label, then acronym cards by acronym. `ticks` (concept
    -> verdict, None: unticked), the queue note's, override the stored ones: a
    card imported by mistake can't be taken back by importing again."""
    verdicts = knowledge(conn)
    for cid, v in (ticks or {}).items():
        if v is None:
            verdicts.pop(cid, None)
        else:
            verdicts[cid] = v
    labels = {c.concept_id: c.label for c in _load_concepts(conn)}
    chosen: dict[int, tuple[str, str | None, int | None]] = {}       # concept -> (text, doc, page)
    for cid, text, kind, doc, page, score in conn.execute(
            "SELECT d.concept_id, d.text, d.source_kind, d.doc_id, d.page_no, d.score FROM concept_definitions d "
            "JOIN concepts c USING (concept_id) WHERE c.source = 'article' AND c.status = 'active' "
            "AND (d.source_kind = 'manual' OR (d.source_kind = 'mined' AND d.score >= ?)) "
            "ORDER BY d.concept_id, d.source_kind = 'manual' DESC, d.score DESC", (WEAK_MINED,)):
        if cid not in chosen and verdicts.get(cid) != "skip" and cid in labels:
            chosen[cid] = (text, doc if kind == "mined" else None, page if kind == "mined" else None)
    titles = dict(conn.execute("SELECT doc_id, title FROM documents"))

    out: list[Card] = []
    for cid, (text, doc, page) in sorted(chosen.items(), key=lambda x: labels[x[0]].casefold()):
        back = [_field(text)]
        if doc:
            back.append(f"<i>— {_field(display_title(titles.get(doc), doc))}"
                        + (f", p. {page}" if page is not None else "") + "</i>")
        book = best_book(conn, cid)
        if book:
            back.append(f"read more: {_field(display_title(book.title, book.doc_id))}"
                        + (f", pp. {book.pages[0]}–{book.pages[1]}" if book.pages else ""))
        tags = ["studyapp", "known" if verdicts.get(cid) == "known" else "open"]
        out.append(Card(f"studyapp-c{cid}", _field(labels[cid]), "<br>".join(back), tags))
    acronyms = conn.execute("SELECT concept_id, label FROM concept_labels WHERE kind = 'acronym'").fetchall()
    for cid, acronym in sorted(((c, a.upper()) for c, a in acronyms if c in chosen), key=lambda x: (x[1], x[0])):
        tags = ["studyapp", "known" if verdicts.get(cid) == "known" else "open", "acronym"]
        out.append(Card(f"studyapp-a{cid}-{acronym}", _field(acronym), _field(labels[cid]), tags))
    return out


def write_anki(cards: list[Card], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = HEADER + ["\t".join((c.guid, c.front, c.back, " ".join(c.tags))) for c in cards]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8", newline="\n")
