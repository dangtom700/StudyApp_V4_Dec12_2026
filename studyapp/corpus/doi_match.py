"""DOIs not found on page 1: learned from a Crossref title match, or set by the owner.

Ingest takes a document's DOI from page 1's text only (ingest/pdf.py): a printed DOI,
else the DOI of the arXiv id stamped in the margin (`page1_doi`, 2026-12-19). Classic
papers print none (Kluwer 1997-2001: their DOIs were assigned later) and some journals
print it on the last pages (Science Advances). Such a paper, once downloaded, stayed
on the acquisition list, which drops a paper only when a library document holds its DOI.

Page 1 is read again (`reread_page1`, run first by `learn_dois`) for the articles whose
DOI today's rules would read differently: those with none (the arXiv stamp was not read
before 2026-12-19) and those with a DOI now known to be misread (`10.1115/1.1648308#`,
`10.1016/j.mat-` cut by a line break; a notice holding the DOI its page 1 marks as the
original article's, 2026-12-24). Re-extracting the library for it would take hours.

`doc_doi` (schema v18) records the DOIs from elsewhere. The effective DOI, copied into
documents.doi so that every reader of that column sees it, is by precedence:

1. an owner row: its DOI, or NULL for "this document has no DOI";
2. the page-1 DOI;
3. a crossref-title row.

Ingest applies it after every re-extraction (it rewrites documents.doi from page 1).

The matcher (`learn_dois`, run by `studyapp crossref`, offline too) gives a DOI-less
article the DOI of a cached Crossref record (a paper the library cites but lacks) when
the record's title fills whole lines of page 1 and its first author's family name is on
that page. A title of LONG_TITLE words may be anywhere on it: some journals' PDFs hold the
body columns before the title (Nature, Climate Research; 2026-12-30). A shorter one must be
near the top: 'Q-learning' and 'Smart manufacturing' also fill lines of other papers.
Below the top the author must follow the title, as a reference names the author first.
Whole lines, not a substring: on the real library a
substring test matched 10 wrong papers (the book "Model predictive control" inside
paper titles), whole lines none of 125. Books are left to the owner (`meta --doi`):
on books the same rule matched mostly wrong records.
"""
from __future__ import annotations

import html
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone

DoiRow = tuple[str | None, str]       # (doi, source)

HEAD_LINES = 40                       # non-empty lines of page 1 where a short title may be
BLOCK_LINES = 4                       # a short title wraps over at most this many lines
LONG_TITLE = 4                        # a title of this many words may be anywhere on page 1 ...
LONG_BLOCK_LINES = 8                  # ... over this many lines (a scan's text may put a word per line)
AUTHOR_LINES = 5                      # below HEAD_LINES the author must be in the lines after the title:
                                      # a reference (the previous article's list) names the author before it
_TAG_RE = re.compile(r"<[^>]*>")      # Crossref titles carry markup: <i>, <scp>, MathML
_WORD_RE = re.compile(r"[a-z0-9]+")


def doi_rows(conn: sqlite3.Connection) -> dict[str, DoiRow]:
    """Every doc_doi row by doc_id; {} on a database from before v18 (read-only commands)."""
    try:
        return {d: (doi, src) for d, doi, src in conn.execute("SELECT doc_id, doi, source FROM doc_doi")}
    except sqlite3.OperationalError:
        return {}


def effective_doi(page1: str | None, row: DoiRow | None) -> str | None:
    if row and row[1] == "owner":
        return row[0]
    return page1 or (row[0] if row else None)


def norm(text: str) -> str:
    """Words of `text`, compared without markup, entities, ligatures (ﬁ), accents or case.
    Tags go without a space: Crossref's `CO<sub>2</sub>` is the PDF's `CO2` (or `CO₂`)."""
    text = html.unescape(_TAG_RE.sub("", text or ""))
    text = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(_WORD_RE.findall(text.lower()))


@dataclass
class Learned:
    doc_id: str
    doi: str
    title: str | None                 # the library document's
    crossref_title: str


@dataclass
class Reread:
    doc_id: str
    old: str | None                   # the DOI read at ingest
    doi: str | None                   # page 1's DOI by today's rules
    title: str | None


@dataclass
class MatchResult:
    learned: list[Learned] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)       # doc_ids matching several DOIs: left alone
    reread: list[Reread] = field(default_factory=list)       # page-1 DOIs read again with today's rules


def _misread(doi: str) -> bool:
    from studyapp.corpus.citations import is_stub
    from studyapp.ingest.identity import is_article_doi

    return not is_article_doi(doi) or is_stub(doi.lower())


def reread_page1(conn: sqlite3.Connection) -> list[Reread]:
    """Give each article that has no doc_doi row the DOI page 1 shows by today's rules
    (identity.page1_doi), when it has none or a misread one. Commits per document."""
    from studyapp.ingest.identity import ORIGINAL_ARTICLE, page1_doi

    marked = {d for (d,) in conn.execute(      # pages naming another article's DOI beside their own
        "SELECT d.doc_id FROM documents d JOIN pages p ON p.doc_id = d.doc_id AND p.page_no = 1 "
        "WHERE d.kind = 'article' AND p.text LIKE ?", (f"%{ORIGINAL_ARTICLE}%",))}
    todo = [(d, doi, title) for d, doi, title in conn.execute(
        "SELECT doc_id, doi, title FROM documents WHERE kind = 'article' AND text_status = 'ok' "
        "AND doc_id NOT IN (SELECT doc_id FROM doc_doi) ORDER BY doc_id") 
            if doi is None or d in marked or _misread(doi)]
    out = []
    for doc_id, old, title in todo:
        row = conn.execute("SELECT text FROM pages WHERE doc_id = ? AND page_no = 1", (doc_id,)).fetchone()
        if not row or not row[0] or (old and old not in row[0]):
            continue                    # no page 1, or a DOI that didn't come from it: not ours to correct
        doi = page1_doi(row[0])
        if doi != old:
            conn.execute("UPDATE documents SET doi = ? WHERE doc_id = ?", (doi, doc_id))
            conn.commit()
            out.append(Reread(doc_id, old, doi, title))
    return out


def _records(conn: sqlite3.Connection) -> dict[str, list[tuple[str, str, str]]]:
    """norm(title) -> [(doi, first author's family name, title)] for the cached records
    a DOI-less article may be: found, not a book or chapter, not held by any document."""
    from studyapp.use.acquisitions import BOOK_TYPES        # here: ingest imports this module
    not_article = BOOK_TYPES | {"book-chapter"}
    held = {d for (d,) in conn.execute("SELECT lower(doi) FROM documents WHERE doi IS NOT NULL")}
    out: dict[str, list[tuple[str, str, str]]] = {}
    for doi, title, type_, authors in conn.execute(
            "SELECT doi, title, type, authors FROM crossref_works WHERE found = 1 AND title IS NOT NULL"):
        names = json.loads(authors or "[]")
        surname = norm(names[0].split(",")[0]).split()[-1:] if names else []
        key = norm(title)
        if type_ in not_article or doi in held or not surname or len(key.split()) < 2:
            continue
        out.setdefault(key, []).append((doi, surname[0], title))
    return out


def page_words(page: str) -> set[str]:
    """The words of a page, for finding a surname: without the footnote mark run onto it ("Nitta1")."""
    return {w.rstrip("0123456789") for w in norm(page).split()}


def _blocks(page: str):
    """(a run of whole lines that may be a title, the text its author must be in): the page,
    or, below HEAD_LINES, the AUTHOR_LINES after the title."""
    lines = [n for n in (norm(line) for line in page.split("\n")) if n]
    for i in range(len(lines)):
        for k in range(1, min(LONG_BLOCK_LINES, len(lines) - i) + 1):
            block = " ".join(lines[i:i + k])
            if len(block.split()) < LONG_TITLE and (i + k > HEAD_LINES or k > BLOCK_LINES):
                continue
            yield block, page if i + k <= HEAD_LINES else "\n".join(lines[i + k:i + k + AUTHOR_LINES])


def learn_dois(conn: sqlite3.Connection) -> MatchResult:
    """Give DOI-less articles the DOI of a cached Crossref record they match (see the
    module doc). Writes a crossref-title row and documents.doi, committing per document."""
    result = MatchResult(reread=reread_page1(conn))
    records = _records(conn)
    if not records:
        return result
    docs = conn.execute(
        "SELECT d.doc_id, d.title, p.text FROM documents d JOIN pages p ON p.doc_id = d.doc_id AND p.page_no = 1 "
        "WHERE d.kind = 'article' AND d.text_status = 'ok' AND d.doi IS NULL "
        "AND d.doc_id NOT IN (SELECT doc_id FROM doc_doi) ORDER BY d.doc_id").fetchall()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for doc_id, title, page in docs:
        hits = {(doi, ctitle) for b, near in _blocks(page) for doi, surname, ctitle in records.get(b, ())
                if surname in page_words(near)}
        if len({doi for doi, _ in hits}) > 1:
            result.ambiguous.append(doc_id)
        elif hits:
            doi, ctitle = min(hits)
            conn.execute("INSERT INTO doc_doi(doc_id, doi, source, evidence, at) VALUES (?, ?, 'crossref-title', ?, ?)",
                         (doc_id, doi, ctitle, now))
            conn.execute("UPDATE documents SET doi = ? WHERE doc_id = ?", (doi, doc_id))
            conn.commit()
            result.learned.append(Learned(doc_id, doi, title, ctitle))
    return result


# --- the owner's DOIs (`studyapp meta <doc> --doi DOI|none|reset`) --------------------

_PASTED_PREFIX_RE = re.compile(r"(?i)^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)")


def parse_doi(value: str) -> str:
    """A DOI as the owner may paste it (bare, `doi:...`, a doi.org link): cleaned, lowercase."""
    from studyapp.ingest.identity import DOI_RE, clean_doi

    doi = clean_doi(_PASTED_PREFIX_RE.sub("", value.strip()))
    if not DOI_RE.fullmatch(doi):
        raise ValueError(value)
    return doi.lower()


@dataclass
class OwnerDoi:
    doi: str | None                   # the document's DOI now
    made_article: bool                # a file from articles/ filed as a book became an article
    others: list[str]                 # other documents holding the same DOI (a second copy?)


def _page1_doi(conn: sqlite3.Connection, doc_id: str) -> str | None:
    from studyapp.ingest.identity import page1_doi

    row = conn.execute("SELECT text FROM pages WHERE doc_id = ? AND page_no = 1", (doc_id,)).fetchone()
    return page1_doi(row[0]) if row else None


def set_owner_doi(conn: sqlite3.Connection, doc_id: str, value: str) -> OwnerDoi:
    """`value`: a DOI (kept across re-extraction), "none" (no DOI: also undoes a wrong
    match, and the matcher won't redo it) or "reset" (back to page 1's; the matcher may
    learn one again). Raises ValueError for anything else. Commits."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    command = value.strip().lower()
    made_article, others = False, []
    if command == "reset":
        conn.execute("DELETE FROM doc_doi WHERE doc_id = ?", (doc_id,))
        doi = _page1_doi(conn, doc_id)
    else:
        doi = None if command == "none" else parse_doi(value)
        conn.execute("INSERT INTO doc_doi(doc_id, doi, source, evidence, at) VALUES (?, ?, 'owner', NULL, ?) "
                     "ON CONFLICT(doc_id) DO UPDATE SET doi = excluded.doi, source = 'owner', evidence = NULL, "
                     "at = excluded.at", (doc_id, doi, now))
        if doi:
            # As ingest would: any DOI makes a file from articles/ an article.
            made_article = conn.execute(
                "UPDATE documents SET kind = 'article' WHERE doc_id = ? AND kind = 'book' "
                "AND source_path LIKE 'articles/%'", (doc_id,)).rowcount > 0
            others = [d for (d,) in conn.execute(
                "SELECT doc_id FROM documents WHERE lower(doi) = ? AND doc_id != ? ORDER BY doc_id", (doi, doc_id))]
    conn.execute("UPDATE documents SET doi = ? WHERE doc_id = ?", (doi, doc_id))
    conn.commit()
    return OwnerDoi(doi, made_article, others)


def doi_source(conn: sqlite3.Connection, doc_id: str) -> str:
    """Where a document's DOI came from: "page 1", "learned from Crossref title",
    "set by you" (also for the owner's "none"), or "" when it has none."""
    row = doi_rows(conn).get(doc_id)
    if row and row[1] == "owner":
        return "set by you"
    (doi,) = conn.execute("SELECT doi FROM documents WHERE doc_id = ?", (doc_id,)).fetchone() or (None,)
    if not doi:
        return ""
    return "learned from Crossref title" if row and row[0] == doi.lower() else "page 1"


# --- what the acquisitions report lists ----------------------------------------------

@dataclass
class DoiRecord:
    doc_id: str
    doi: str | None
    source: str                       # crossref-title | owner
    evidence: str | None              # crossref-title: the Crossref title matched
    at: str


def doi_records(conn: sqlite3.Connection) -> list[DoiRecord]:
    """Every doc_doi row, newest first; [] on a database from before v18."""
    try:
        return [DoiRecord(*r) for r in conn.execute(
            "SELECT doc_id, doi, source, evidence, at FROM doc_doi ORDER BY at DESC, doc_id")]
    except sqlite3.OperationalError:
        return []
