"""How well retrieval finds what the owner chose by hand (`studyapp synth --eval`).

The gold set: the articles in the tables of the owner's own synthesis notes
(notes/syntheses/*.md with a `question:`): the synthesis matrix holds the papers
that answer the question, the text around it also links background. A note
without such a table counts all its links. Each note's question is the input and
its `concept:` what the question is about. Notes under evidence/ are this
program's and are not read. Small and on few topics: it catches bad
retrieval, it doesn't prove good retrieval.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

_LINK_RE = re.compile(r"\]\((?:\.\./)+(articles|books)/([^)]+)\.md\)")
MIN_GOLD = 5


@dataclass
class Gold:
    name: str
    question: str
    about: str | None
    docs: set[str]
    unmatched: int = 0          # links to notes that no longer exist


def note_docs(conn: sqlite3.Connection) -> dict[tuple[str, str], str]:
    """(folder, note name) -> doc_id, by the export's names."""
    from studyapp.use.export_obsidian import FOLDER, _allocate, _load_concepts, _load_docs
    concepts, docs = _load_concepts(conn), _load_docs(conn, ("book", "article"))
    _allocate(concepts, docs)
    return {(FOLDER[d.kind], d.name): d.doc_id for d in docs}


def gold_sets(conn: sqlite3.Connection, vault: Path) -> list[Gold]:
    names = note_docs(conn)
    out = []
    for path in sorted((vault / "syntheses").glob("*.md")):
        text = path.read_text(encoding="utf-8").lstrip("\ufeff").replace("\r\n", "\n")
        end = text.find("\n---\n", 3)
        if not text.startswith("---\n") or end < 0:
            continue
        front = {}
        for line in text[4:end].splitlines():
            key, _, value = line.partition(":")
            try:
                front[key.strip()] = json.loads(value)
            except ValueError:
                front[key.strip()] = value.strip()
        found = lambda t: {(folder, unquote(name)) for folder, name in _LINK_RE.findall(t)}      # noqa: E731
        links = found("\n".join(line for line in text.splitlines() if line.startswith("|")))
        if len(links & names.keys()) < MIN_GOLD:
            links = found(text)
        docs = {names[x] for x in links if x in names}
        if front.get("question") and len(docs) >= MIN_GOLD:
            out.append(Gold(path.stem, str(front["question"]), front.get("concept") or None, docs, len(links - names.keys())))
    return out


def recall(ranked: list[str], gold: set[str], at: int) -> float:
    return len(gold & set(ranked[:at])) / len(gold) if gold else 0.0
