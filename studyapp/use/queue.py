"""Reading queue: what fills the gaps in what you know (`studyapp queue`; vault
note reports/queue.md, written by use/export_reports.py).

A gap is an active concept that your articles' authors chose as a keyword
(demand > 0) and that you haven't ticked in the queue note: `[x]` known, `[-]`
not interested. Ticks are owner data in concept_knowledge (schema v17): read
back from the note by `studyapp reports`, never rewritten by a rebuild. Gaps
are ordered by demand, so the specific topics a field names come before
generic head words. A broad tick doesn't clear its narrower concepts: the
broader links are head-word based ("machine learning" -> "learning").

For each of the first `top` gaps (design: docs/superpowers/specs/2026-12-13-reading-queue-design.md):
- the book: over the substantive books (coverage.SUBSTANTIVE_CHUNKS tagged
  chunks, or owner-accepted; rejected tags left out), the most tagged chunks
  times the square root of the share of the book they are, so a focused book
  beats a handbook with one chapter on it; the pages to read are the first
  PAGES-page stretch with at least DENSE of the most tagged chunks any stretch
  has: a handbook's chapter, or the start of a book on the concept throughout
  (a whole-book run said "pp. 1-558" on the first real run, and the densest
  stretch alone pp. 493-535 of a PEM fuel cell handbook);
- the article: a review first, then an author keyword, then the most chunks;
- the primary definition's first sentence.
Reads only, apart from save_ticks.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import unquote

from studyapp.use.coverage import SUBSTANTIVE_CHUNKS, coverage
from studyapp.use.export_obsidian import MARKER

QUEUE_TOP = 50              # gaps in the note, each with its book and article
PAGES = 40                  # the stretch of pages to read in the book
DENSE = 0.8                 # ... the first one this close to the densest
CANDIDATES = 50             # books with the most tagged chunks, scored for focus
DEFINITION_CHARS = 240
REVIEW_RE = re.compile(r"\b(review|survey|overview|tutorial|state[- ]of[- ]the[- ]art)\b", re.I)
VERDICT = {"x": "known", "X": "known", "-": "skip", " ": None}
MARK = {"known": "x", "skip": "-", None: " "}
LISTS = ("open", "known", "skipped")        # the note's frontmatter lists, in the order the lines are
_TICK_RE = re.compile(r"^- \[(.)\] ")
_CONCEPT_LINK_RE = re.compile(r"\]\(\.\./concepts/([^)]*)\.md\)")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(])")


@dataclass
class Source:
    doc_id: str
    kind: str
    title: str | None
    chunks: int                         # chunks tagged with the concept
    pages: tuple[int, int] | None = None


@dataclass
class Gap:
    concept_id: int
    label: str                          # pref_label
    demand: int                         # articles whose authors chose it as a keyword
    books: int                          # documents that treat it substantively (coverage.py)
    articles: int
    verdict: str | None = None          # known | skip | None (open)
    definition: str | None = None
    book: Source | None = None
    article: Source | None = None


@dataclass
class Queue:
    open: list[Gap]                     # most demand first
    known: list[Gap]                    # by label
    skipped: list[Gap]


def knowledge(conn: sqlite3.Connection) -> dict[int, str]:
    """The stored ticks; none from a database opened read-only before schema v17."""
    try:
        return dict(conn.execute("SELECT concept_id, verdict FROM concept_knowledge"))
    except sqlite3.OperationalError:
        return {}


def queue(conn: sqlite3.Connection, ticks: dict[int, str | None] | None = None, top: int = QUEUE_TOP) -> Queue:
    """`ticks` (concept -> verdict, None: unticked) override the stored ones; the
    first `top` open gaps get their definition, book and article."""
    verdicts = knowledge(conn)
    for cid, v in (ticks or {}).items():
        if v is None:
            verdicts.pop(cid, None)
        else:
            verdicts[cid] = v
    out = Queue([], [], [])
    for c in coverage(conn):
        v = verdicts.get(c.concept_id)
        if v is None and c.demand <= 0:
            continue
        gap = Gap(c.concept_id, c.label, c.demand, c.sub_books, c.sub_articles, v)
        {None: out.open, "known": out.known, "skip": out.skipped}[v].append(gap)
    out.open.sort(key=lambda g: (-g.demand, g.label))
    out.known.sort(key=lambda g: g.label)
    out.skipped.sort(key=lambda g: g.label)
    for g in out.open[:top]:
        g.definition = definition(conn, g.concept_id)
        g.book = best_book(conn, g.concept_id)
        g.article = best_article(conn, g.concept_id)
    return out


def definition(conn: sqlite3.Connection, concept_id: int) -> str | None:
    """The primary definition's first sentence, on one line."""
    row = conn.execute("SELECT text FROM concept_definitions WHERE concept_id = ? AND is_primary = 1",
                       (concept_id,)).fetchone()
    if not row:
        return None
    text = " ".join(row[0].split())
    text = _SENTENCE_RE.split(text, 1)[0]
    return text if len(text) <= DEFINITION_CHARS else text[:DEFINITION_CHARS].rsplit(" ", 1)[0] + " …"


def _candidates(conn: sqlite3.Connection, concept_id: int, kind: str) -> list[tuple[str, str | None, bool, int]]:
    """(doc, title, author keyword?, tagged chunks) for `kind`'s substantive documents, owner verdicts applied."""
    verdict = dict(conn.execute("SELECT doc_id, verdict FROM tag_review WHERE concept_id = ?", (concept_id,)))
    rows = {doc: (doc, title, bool(author), n) for doc, title, author, n in conn.execute(
        "SELECT t.doc_id, d.title, max(t.origin = 'author'), max(coalesce(t.n_chunks, 0)) "
        "FROM doc_concepts t JOIN documents d USING (doc_id) WHERE t.concept_id = ? AND d.kind = ? "
        "GROUP BY t.doc_id", (concept_id, kind))}
    for doc, title in conn.execute(
            "SELECT r.doc_id, d.title FROM tag_review r JOIN documents d USING (doc_id) "
            "WHERE r.concept_id = ? AND r.verdict = 'accept' AND d.kind = ?", (concept_id, kind)):
        rows.setdefault(doc, (doc, title, False, 0))
    return [r for doc, r in rows.items() if verdict.get(doc) != "reject"
            and (r[2] or r[3] >= SUBSTANTIVE_CHUNKS or verdict.get(doc) == "accept")]


def best_book(conn: sqlite3.Connection, concept_id: int) -> Source | None:
    books = sorted(_candidates(conn, concept_id, "book"), key=lambda r: (-r[3], r[0]))[:CANDIDATES]
    if not books:
        return None
    marks = ",".join("?" * len(books))
    total = dict(conn.execute(f"SELECT doc_id, count(*) FROM chunks WHERE doc_id IN ({marks}) GROUP BY doc_id",
                              [b[0] for b in books]))
    doc, title, _, n = max(books, key=lambda b: (b[3] * math.sqrt(b[3] / (total.get(b[0]) or 1)), b[0]))
    return Source(doc, "book", title, n, pages(conn, concept_id, doc))


def pages(conn: sqlite3.Connection, concept_id: int, doc_id: str) -> tuple[int, int] | None:
    """The first PAGES-page stretch holding at least DENSE of the most tagged
    chunks any stretch holds, from its first tagged page to its last."""
    spans = [(a, b if b is not None else a) for a, b in conn.execute(
        "SELECT ch.page_start, ch.page_end FROM chunks ch "
        "JOIN chunk_concepts cc ON cc.chunk_id = ch.chunk_id AND cc.concept_id = ? "
        "WHERE ch.doc_id = ? AND ch.page_start IS NOT NULL ORDER BY ch.seq", (concept_id, doc_id))]
    if not spans:
        return None
    stretches, i = [], 0                    # (chunks, first, past the last), from each tagged chunk on
    for j, (start, _) in enumerate(spans):
        while i < len(spans) and spans[i][0] - start < PAGES:
            i += 1
        stretches.append((i - j, j, i))
    most = max(n for n, _, _ in stretches)
    _, j, i = next(x for x in stretches if x[0] >= DENSE * most)
    return spans[j][0], max(e for _, e in spans[j:i])


def best_article(conn: sqlite3.Connection, concept_id: int) -> Source | None:
    arts = _candidates(conn, concept_id, "article")
    if not arts:
        return None
    doc, title, _, n = max(arts, key=lambda r: (bool(REVIEW_RE.search(r[1] or "")), r[2], r[3], r[0]))
    return Source(doc, "article", title, n)


# --- the note's ticks -------------------------------------------------------------------

def read_queue_ticks(path: Path, names: Callable[[], dict[str, int]] | None = None) -> dict[int, str | None] | None:
    """concept -> verdict (None: unticked) from the queue note; None when there is
    no note or it isn't one this program wrote. Lines are matched to the
    frontmatter's concept ids by position when every line's concept link
    agrees with its position; otherwise by the concept note each links to
    (`names()`: note name -> concept), and a line without one is skipped. By
    position alone, deleting one line and adding another shifted the ticks onto
    the wrong concepts (review, 2026-12-13)."""
    try:
        text = path.read_text(encoding="utf-8").lstrip("\ufeff").replace("\r\n", "\n")   # an editor may add a BOM
    except FileNotFoundError:
        return None
    head = text.split(MARKER, 1)[0]
    if MARKER not in text or not head.startswith("---\n"):
        return None
    end = head.find("\n---\n", 3)
    listed: list[int] = []
    for line in head[4:end].splitlines():
        key, _, value = line.partition(": ")
        if key in LISTS:
            listed.extend(json.loads(value))
    lines = [line for line in head[end:].splitlines() if _TICK_RE.match(line)]
    links = [m.group(1) if (m := _CONCEPT_LINK_RE.search(line)) else None for line in lines]
    by_name = names() if names is not None and any(links) else {}
    linked = [by_name.get(unquote(link)) if link else None for link in links]
    by_position = len(lines) == len(listed) and all(c is None or c == listed[i] for i, c in enumerate(linked))
    ticks: dict[int, str | None] = {}
    for i, line in enumerate(lines):
        mark = _TICK_RE.match(line).group(1)
        if mark not in VERDICT:
            continue                        # another status: left as it is
        cid = listed[i] if by_position else linked[i]
        if cid is not None:
            ticks[cid] = VERDICT[mark]
    return ticks


def save_ticks(conn: sqlite3.Connection, ticks: dict[int, str | None]) -> int:
    """Store the note's ticks (owner data); returns how many changed."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    before = conn.total_changes
    with conn:
        for cid, v in ticks.items():
            if v is None:
                conn.execute("DELETE FROM concept_knowledge WHERE concept_id = ?", (cid,))
            else:
                conn.execute("INSERT INTO concept_knowledge VALUES (?, ?, ?) ON CONFLICT(concept_id) DO UPDATE "
                             "SET verdict = excluded.verdict, at = excluded.at WHERE verdict != excluded.verdict",
                             (cid, v, now))
    return conn.total_changes - before
