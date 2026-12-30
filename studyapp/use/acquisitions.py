"""The acquisition list: papers the library cites most but doesn't have, ranked
by who cites them (`studyapp acquisitions`; vault note: use/export_reports.py).

Starts from `missing` (corpus/citations.py): DOIs cited by at least
`min_citers` library documents and held by none. Each citing document adds
CITER_FLOOR + (1 - CITER_FLOOR) x its centrality, so the count of citers
counts most and citers from the library's core topics add weight (the owner's
choice, 2026-12-13). A document's centrality is the mean core-ness of its
TOP_CONCEPTS concepts; a concept's core-ness is log1p(documents that cover it
substantively) over the largest such value (use/coverage.py), so the concepts
the library collects most are 1.

Each paper also gets the concepts its citers share (why it matters), a thin
marker for those of them with no substantive book (coverage's `no-book`: a
paper there fills a gap), its Crossref record when `studyapp crossref` has
cached one (else the text of a citing reference), and `held`: a library
document that may be the paper, so the owner needn't fetch it (the report lists
these apart). Books in the library have no DOI, and some papers have two (the
Kluwer and Springer DOIs of one article, a conference and a journal version), so
a paper can be held without `missing` knowing. `held_via`:

- "title": a document of the same kind with the same title. Matching the kind
  keeps the article "Deep learning" from matching the book of that name; an
  article needs its whole title ("Microplastics in the marine environment" is
  not "Microplastics in the Marine Environment: A Review of the Methods ...").
  A footnote mark glued to the end of a Crossref title ('... A Unified View1') is
  ignored. A chapter whose book isn't found may be a document of its whole title
  (CHAPTER_WORDS words at least): U-Net's container is the series 'Lecture Notes
  in Computer Science'. A document of the chapter's title longer than CHAPTER_PAGES
  is the volume, filed under the chapter it was got for (the library's 'U-Net ...'
  is the 801-page MICCAI 2015 volume): it holds the chapter as "book".
- "book": a cited chapter whose book is in the library (the owner downloaded a
  book twice for a chapter on the list; dedupe deleted it both times).

A paper Crossref has no record of (arXiv's DOIs, EU reports) has no title to compare:
it is held ("title") by an article whose whole title REFERENCES of the references
citing it give.

A title alone matched other works (2026-12-28), so the documents of that title are
checked (`_evidence`): a chapter must be named in its book's first CONTENTS_PAGES pages
(three books are called 'Artificial Intelligence in Healthcare', none the cited one),
and an article with a DOI of its own must name the cited paper's first author on page 1
(Li's and Atzori's 'The internet of things: a survey'). Those that pass are
`held_sure`: there is nothing for the owner to do. An article without a DOI stays a
"maybe" (scans garble names), for the owner to settle with `meta --doi`.

Left off: retracted papers, DOIs that exist nowhere, and DOIs of a whole journal
or series (Crossref type `journal`: the Cochrane reviews cut back to
`10.1002/14651858` pooled 25 different reviews).
Reads only.
"""
from __future__ import annotations

import bisect
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from studyapp.corpus import crossref
from studyapp.corpus.citations import missing
from studyapp.corpus.doi_match import norm, page_words
from studyapp.use.coverage import coverage
from studyapp.use.display import display_title

CITER_FLOOR = 0.25          # what a citer with no central concept still counts
TOP_CONCEPTS = 5            # a citing document's concepts that make up its centrality
CHAPTER_PAGES = 100         # a document of a chapter's title longer than this is its volume
SHARED = 3                  # concepts shown per paper (held by >= 2 of its citers)
BOOK_TYPES = {"book", "monograph", "edited-book", "reference-book", "book-set"}
ARTICLE_TYPES = {"journal-article", "proceedings-article"}
PREFIX_WORDS = 4            # a book title this long may stand for a library book that adds a subtitle
_LIBGEN_RE = re.compile(r" - (?P<title>.+?) \(\d{4}\b")      # "Authors - Title (2021, Publisher) - libgen.li"
_SERIES_RE = re.compile(r"^\[[^\]]*\]\s*")                   # "[Advances in Industrial Control] ..."
_SUBTITLE_RE = re.compile(r":|\s[\u2013\u2014]\s")          # "Climate Change 2021 – The Physical Science Basis"
_WORD_RE = re.compile(r"[a-z0-9]+")
_FOOTNOTE_RE = re.compile(r"(?<=[a-z])(?:[1-9]|[*†‡])$")      # Crossref's 'Toward A Unified View1'; not 'CO2'
CHAPTER_WORDS = 4           # a chapter title this long may be a library document of that whole title
REFERENCES = 2              # references that must give a library title, for a paper without a Crossref record
REFERENCE_WORDS = 3         # ... of this many words ...
CONTENTS_PAGES = 40         # where a book lists its chapters
# Not the document of the same title: part II of Shannon's paper (October 1948); the library has part I
OTHER_PARTS = frozenset({"10.1002/j.1538-7305.1948.tb00917.x"})
REFERENCE_CHARS = 20        # ... and letters: 'Deep learning' is in too many references


@dataclass
class Acquisition:
    doi: str
    citers: int
    score: float
    label: str                              # a citing reference's text
    title: str | None = None                # from Crossref, when cached
    container: str | None = None
    year: int | None = None
    type: str | None = None
    authors: list[str] = field(default_factory=list)
    cited_by: int | None = None             # Crossref's count, world-wide
    concepts: list[str] = field(default_factory=list)      # shared by its citers (pref labels)
    concept_ids: list[int] = field(default_factory=list)
    thin: list[str] = field(default_factory=list)          # of those, the ones with no substantive book
    held: str | None = None                 # doc_id of a library document that may be it
    held_via: str | None = None             # "title" (same title and kind) | "book" (a chapter's book)
    held_sure: bool = False                 # its text confirms it: the book lists the chapter, or page 1 the author
    held_doi: str | None = None             # that document's own DOI: the paper under another DOI


def _norm(title: str) -> str:
    return " ".join(_WORD_RE.findall(title.lower()))


def _title_keys(title: str) -> tuple[set[str], set[str]]:
    """(full, short): the ways a title may name a work. Full: as it is, and the
    title inside a library-genesis download name. Short: those without a subtitle."""
    title = _SERIES_RE.sub("", display_title(title))
    m = _LIBGEN_RE.search(title)
    forms = {title, _FOOTNOTE_RE.sub("", title)} | ({m["title"]} if m else set())
    keep = lambda keys: {k for k in keys if len(k.split()) >= 2}      # noqa: E731
    full = keep(_norm(f) for f in forms)
    return full, keep(_norm(part) for f in forms for part in (f.split(":")[0], _SUBTITLE_RE.split(f)[0])) - full


class _Titles:
    """Library titles per kind. Articles match on their whole title. A book may drop
    its subtitle, on one side only: two different books may share a main title
    ('Advancing cybersecurity: a comprehensive review ...' and 'Advancing
    cybersecurity: AI-driven ...'). A cited book title of PREFIX_WORDS words or more
    also matches the one library book that starts with it ('Transdisciplinary
    Perspectives on Complex Systems' for '... Systems - New findings and approaches')."""

    def __init__(self, conn: sqlite3.Connection):
        self.full: dict[tuple[str, str], list[str]] = {}       # several documents may share a title
        self.short: dict[tuple[str, str], list[str]] = {}
        for doc_id, kind, title in conn.execute("SELECT doc_id, kind, title FROM documents ORDER BY doc_id"):
            full, short = _title_keys(title or "")
            for k in full:
                self.full.setdefault((kind, k), []).append(doc_id)
            for k in short:
                self.short.setdefault((kind, k), []).append(doc_id)
        self.books = sorted(k for kind, k in self.full if kind == "book")

    def find(self, kind: str, title: str) -> list[str]:
        full, short = _title_keys(title)
        if kind != "book":
            return next((self.full[(kind, k)] for k in full if (kind, k) in self.full), [])
        for k in full:
            hit = self.full.get((kind, k)) or self.short.get((kind, k))
            if hit:
                return hit
        hit = next((self.full[(kind, k)] for k in short if (kind, k) in self.full), None)
        return hit or next(filter(None, (self._starting(k) for k in full)), [])

    def whole(self, title: str) -> list[str]:
        """The articles or books of exactly this title, if it has CHAPTER_WORDS words or more:
        a chapter downloaded alone, or a volume filed under the chapter it was got for."""
        for k in _title_keys(title)[0]:
            if len(k.split()) >= CHAPTER_WORDS:
                hit = self.full.get(("article", k)) or self.full.get(("book", k))
                if hit:
                    return hit
        return []

    def _starting(self, key: str) -> list[str]:
        """The one library book whose title starts with `key` and goes on, if just one does."""
        if len(key.split()) < PREFIX_WORDS:
            return []
        found: set[str] = set()
        for k in self.books[bisect.bisect_left(self.books, key + " "):]:
            if not k.startswith(key + " "):
                break
            found.update(self.full[("book", k)])
        return list(found) if len(found) == 1 else []


class _References:
    """Library articles by the title a reference text gives."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.titles: list[tuple[str, str]] = []           # (words run together, doc_id), longest first
        self.words: dict[str, list[str]] = {}
        for doc_id, title in conn.execute("SELECT doc_id, title FROM documents WHERE kind = 'article' ORDER BY doc_id"):
            words = _norm(display_title(title or "")).split()
            if len(words) >= REFERENCE_WORDS and len("".join(words)) >= REFERENCE_CHARS:
                self.titles.append(("".join(words), doc_id))
                self.words[doc_id] = words
        self.titles.sort(key=lambda x: (-len(x[0]), x[1]))

    def find(self, doi: str) -> str | None:
        """The article whose title stands whole, between punctuation, in REFERENCES of the
        references citing `doi`. A colon after it means the cited title goes on."""
        refs = [t.lower() for (t,) in self.conn.execute(
            "SELECT ref_text FROM citations WHERE cited_doi = ?", (doi,)) if t]
        run = "\n".join("".join(_WORD_RE.findall(t)) for t in refs)
        for key, doc_id in self.titles:
            if run.count(key) < REFERENCES:               # cheap: rules out nearly every title
                continue
            whole = re.compile(r"(?:^|[^\w\s-])\s*" + r"[\W_]+".join(self.words[doc_id]) + r"\s*(?:$|[^\w\s:-])")
            if sum(1 for t in refs if whole.search(t)) >= REFERENCES:
                return doc_id
        return None


def _evidence(conn: sqlite3.Connection, doc_id: str, work: crossref.Work, via: str) -> bool | None:
    """Whether a document of the right title holds `work`, by its own text: True, False, or
    None when it can't tell (no text, no author on record, an article without a DOI)."""
    doi, status = conn.execute("SELECT doi, text_status FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    if status != "ok":
        return None
    if via == "book":
        pages = [t or "" for (t,) in conn.execute(
            "SELECT text FROM pages WHERE doc_id = ? AND page_no <= ? ORDER BY page_no", (doc_id, CONTENTS_PAGES))]
        run = "".join(norm(" ".join(pages)).split())      # joined: a contents line breaks anywhere
        return "".join(norm(work.title or "").split()) in run if run else None
    if not doi:
        return None
    page = conn.execute("SELECT text FROM pages WHERE doc_id = ? AND page_no = 1", (doc_id,)).fetchone()
    surname = norm(work.authors[0].split(",")[0]).split()[-1:] if work.authors else []
    if not surname or not page or not page[0]:
        return None
    return surname[0] in page_words(page[0])


def _held(conn: sqlite3.Connection, docs: list[str], work: crossref.Work, via: str) -> tuple[str | None, bool]:
    """(the document of `docs` that may be `work`, whether its text confirms it)."""
    maybe = None
    for d in docs:
        found = _evidence(conn, d, work, via)
        if found:
            return d, True
        if found is None and maybe is None:
            maybe = d
    return maybe, False


def retracted_missing(conn: sqlite3.Connection, min_citers: int = 5) -> list:
    """The missing papers left off the list because they were retracted (prep/retraction.py)."""
    gone = crossref.retracted_dois(conn)
    return [m for m in missing(conn, min_citers, None) if m.doi in gone]


def unregistered_missing(conn: sqlite3.Connection, min_citers: int = 5) -> list:
    """The cited DOIs left off the list because they exist nowhere: cut short when a
    reference list was read, each pooling the citations of several different works."""
    gone = crossref.unregistered_dois(conn) - crossref.retracted_dois(conn)
    return [m for m in missing(conn, min_citers, None) if m.doi in gone]


def serial_missing(conn: sqlite3.Connection, min_citers: int = 5) -> list:
    """The cited DOIs left off the list because they name a whole journal or series:
    papers' DOIs cut back to their journal's."""
    gone = crossref.serial_dois(conn) - crossref.retracted_dois(conn) - crossref.unregistered_dois(conn)
    return [m for m in missing(conn, min_citers, None) if m.doi in gone]


def ghost_missing(conn: sqlite3.Connection, min_citers: int = 5) -> list:
    """The cited DOIs left off the list because reference managers attach them to
    unrelated references (`crossref.GHOST_DOIS`)."""
    gone = crossref.GHOST_DOIS - crossref.retracted_dois(conn) - crossref.unregistered_dois(conn) \
        - crossref.serial_dois(conn)
    return [m for m in missing(conn, min_citers, None) if m.doi in gone]


def acquisitions(conn: sqlite3.Connection, min_citers: int = 5, top: int | None = None) -> list[Acquisition]:
    # retracted: never worth fetching; a DOI that exists nowhere or names a whole journal: not a
    # work; a ghost: its citers meant other works
    gone = crossref.retracted_dois(conn) | crossref.unregistered_dois(conn) | crossref.serial_dois(conn) \
        | crossref.GHOST_DOIS
    wanted = [m for m in missing(conn, min_citers, None) if m.doi not in gone]
    if not wanted:
        return []
    cov = {c.concept_id: c for c in coverage(conn)}
    peak = math.log1p(max((c.sub_books + c.sub_articles for c in cov.values()), default=0)) or 1.0
    core = {cid: math.log1p(c.sub_books + c.sub_articles) / peak for cid, c in cov.items()}

    citers: dict[str, list[str]] = {}
    for m in wanted:
        citers[m.doi] = [d for (d,) in conn.execute("SELECT src_doc FROM citations WHERE cited_doi = ?", (m.doi,))]
    citing = {d for ds in citers.values() for d in ds}
    rejected = {(d, c) for d, c in conn.execute("SELECT doc_id, concept_id FROM tag_review WHERE verdict = 'reject'")}
    scored: dict[str, list[tuple[float, int]]] = {}
    for doc_id, cid, score in conn.execute(
            "SELECT doc_id, concept_id, max(score) FROM doc_concepts GROUP BY doc_id, concept_id"):
        if doc_id in citing and cid in cov and (doc_id, cid) not in rejected:
            scored.setdefault(doc_id, []).append((score, cid))
    top_concepts = {d: [c for _, c in sorted(rows, reverse=True)[:TOP_CONCEPTS]] for d, rows in scored.items()}
    weight = {d: CITER_FLOOR + (1 - CITER_FLOOR) * (sum(core[c] for c in cs) / len(cs) if cs else 0.0)
              for d, cs in ((d, top_concepts.get(d, [])) for d in citing)}

    records = crossref.works(conn, list(citers))
    library, references = _Titles(conn), _References(conn)
    out: list[Acquisition] = []
    for m in wanted:
        a = Acquisition(m.doi, m.citers, sum(weight[d] for d in citers[m.doi]), m.label)
        shared = Counter(c for d in citers[m.doi] for c in top_concepts.get(d, []))
        a.concept_ids = [c for c, n in sorted(shared.items(), key=lambda x: (-x[1], -core[x[0]], x[0]))
                         if n >= 2][:SHARED]
        a.concepts = [cov[c].label for c in a.concept_ids]
        a.thin = [cov[c].label for c in a.concept_ids if "no-book" in cov[c].flags]
        w = records.get(m.doi)
        if w and w.found:
            # the title with its subtitle (Crossref keeps them apart), then without: a library
            # name may carry either
            titles = [t for t in (f"{w.title}: {w.subtitle}" if w.title and w.subtitle else None, w.title) if t]
            a.title, a.container, a.year, a.type, a.authors, a.cited_by = (
                titles[0] if titles else None, w.container, w.year, w.type, w.authors, w.cited_by)
            kind = "book" if w.type in BOOK_TYPES else "article" if w.type in ARTICLE_TYPES else None
            docs: list[str] = []
            if m.doi in OTHER_PARTS:
                pass
            elif kind and titles:
                docs, a.held_via = next(filter(None, (library.find(kind, t) for t in titles)), []), "title"
            elif w.type == "book-chapter":
                docs, a.held_via = library.find("book", w.container) if w.container else [], "book"
                if not docs and titles:      # the container may be a series ('Lecture Notes in Computer Science')
                    docs, a.held_via = next(filter(None, (library.whole(t) for t in titles)), []), "title"
                    if docs and (conn.execute("SELECT page_count FROM documents WHERE doc_id = ?", (docs[0],))
                                   .fetchone()[0] or 0) > CHAPTER_PAGES:
                        a.held_via = "book"      # the volume, filed under the chapter it was got for
            a.held, a.held_sure = _held(conn, docs, w, a.held_via)
        else:
            a.held, a.held_via = references.find(m.doi), "title"
        if a.held:
            (a.held_doi,) = conn.execute("SELECT doi FROM documents WHERE doc_id = ?", (a.held,)).fetchone()
        else:
            a.held_via = None
        out.append(a)
    out.sort(key=lambda a: (-a.score, -a.citers, a.doi))
    return out[:top] if top else out
