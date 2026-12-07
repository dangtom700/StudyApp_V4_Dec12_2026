"""Article metadata from the first page: journal, year, dates, abstract, keywords.

98% of the library is Elsevier, whose first page is regular (survey of the
9,158 articles, 2026-12-04):

    Contents lists available at ScienceDirect      (or: `<Journal> 314 (2024) 118735`)
    <Journal name>
    journal homepage: www.elsevier.com/locate/<code>
    ...
    A R T I C L E  I N F O                         (spaced, lowercase, or one letter per line)
    Keywords:
    <one keyword per line>
    A B S T R A C T
    <abstract>
    1. Introduction
    ...
    Received 2 June 2026; Received in revised form ...; Accepted 9 Aug 2026

Conference papers put `Keywords: a; b; c.` on one line, and "Journal
Pre-proof" cover pages give `To appear in:` and `Received Date:` instead.
Anything not found is left NULL. The keyword harvester is M1's step 1
(docs/architecture.md), pulled forward: raw author keywords only, no stemmed
fallback; they go to doc_keywords with concept_id NULL until M1 maps them.

Incremental: a document is parsed again only when its doc_text changes
(stage_state 'meta').
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from studyapp.ingest.identity import clean_title

STAGE = "meta"
ABSTRACT_MAX = 3000
MAX_KEYWORDS = 15
KEYWORD_MAX_CHARS = 100

_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_DATE = r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})|([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})"
# "Received 2 June 2026", "Received Date:\n13 January 2026"; never "Received in revised form".
_RECEIVED_RE = re.compile(rf"(?i)\breceived(?:\s+date)?\s*:?\s*(?:{_DATE})")
_ACCEPTED_RE = re.compile(rf"(?i)\baccepted(?:\s+date)?\s*:?\s*(?:{_DATE})")

_BETWEEN_RE = re.compile(r"(?is)contents lists? available at\s+sciencedirect[ \t]*\n(.{3,200}?)\n[ \t]*journal homepage\s*:")
_HOMEPAGE_RE = re.compile(r"(?im)^[ \t]*([^\n]+?)[ \t]*\n[ \t]*journal homepage\s*:")
_TO_APPEAR_RE = re.compile(r"(?i)to appear in:\s*\n\s*([^\n]+)")
# `Applied Thermal Engineering 306 (2026) 133058` on a line of its own (top or foot of page 1).
_CITATION_LINE_RE = re.compile(
    r"(?m)^[ \t]*([A-Z][^\n\d]{3,100}?)[ \t]+\d{1,4}[ \t]+\((\d{4})\)[ \t]+[\de–-]+[ \t]*$")
_CONTINUATION_WORDS = ("and ", "of ", "an ", "for ", "in ", "incorporating ", "& ")
_ELSEVIER_DOI_RE =re.compile(r"^10\.1016/j\.([a-z]+)\.(\d{4})\.")
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")

# Section headers. "Spaced" = A B S T R A C T, a b s t r a c t, or one letter per line.
def _spaced(word: str) -> str:
    letters = list(word)
    return "(?:" + "|".join([
        r"[ \t]?".join(letters),          # abstract, a b s t r a c t, a bstract
        r"[ \t]*\n[ \t]*".join(letters),  # one letter per line
    ]) + ")"

_ABSTRACT_HDR_RE = re.compile(rf"(?im)^[ \t]*{_spaced('abstract')}\b[ \t]*[:.—–-]?[ \t]*")
_KEYWORDS_HDR_RE = re.compile(
    r"(?im)^[ \t]*(?:k[ \t]?e[ \t]?y[ \t]?[- ]?w[ \t]?o[ \t]?r[ \t]?d[ \t]?s?|index terms)"
    r"[ \t]*[:.—–-]?[ \t]*")
# Where an abstract ends.
_ABSTRACT_END_RE = re.compile(
    r"\n[ \t]*(?:(?:1\.?|I\.)[ \t]*Introduction\b|Introduction[ \t]*\n|Nomenclature\b|Keywords?\b"
    r"|k e y w o r d s|©|Copyright\b|(?:[∗*][ \t]*)?Corresponding author|E-mail address"
    r"|https?://|Received \d|Available online)", re.I)
# Lines that end a keyword list.
_KEYWORD_STOP_RE = re.compile(
    rf"(?i)^(?:{_spaced('abstract')}|abstract\b|(?:1\.?|I\.)\s|introduction\b|nomenclature\b|abbreviations\b"
    r"|highlights\b|received\b|available online|article history|https?:|e-mail|©|copyright\b"
    r"|(?:[∗*]\s*)?corresponding|graphical abstract|a\s?r\s?t\s?i\s?c\s?l\s?e)")
_BULLET_RE = re.compile(r"^[\s•·▪–—*\-]+")
_WS_RE = re.compile(r"\s+")


@dataclass
class ArticleMeta:
    journal: str | None = None
    journal_code: str | None = None
    year: int | None = None
    received: str | None = None
    accepted: str | None = None
    abstract: str | None = None
    keywords: list[str] = field(default_factory=list)


def _iso(m: re.Match) -> str | None:
    g = m.groups()
    day, month, year = (g[0], g[1], g[2]) if g[0] else (g[4], g[3], g[5])
    mon = _MONTHS.get(month[:3].lower())
    if not mon or not 1 <= int(day) <= 31:
        return None
    return f"{int(year):04d}-{mon:02d}-{int(day):02d}"


def _date(regex: re.Pattern, text: str) -> str | None:
    for m in regex.finditer(text):
        iso = _iso(m)
        if iso:
            return iso
    return None


def _dehyphen(text: str) -> str:
    """Join words split by a soft hyphen at a line wrap (`po\\xad\\ntential`)."""
    return re.sub(r"\xad[ \t]*\n[ \t]*", "", text).replace("\xad", "")


def _journal(text: str) -> str | None:
    """Two-column extraction often puts the header at the end of the page, so
    the whole page is searched."""
    m = _BETWEEN_RE.search(text)
    if m and "\n\n" not in m.group(1):
        return _WS_RE.sub(" ", m.group(1)).strip()
    for regex in (_HOMEPAGE_RE, _TO_APPEAR_RE):
        m = regex.search(text)
        if m:
            name = _WS_RE.sub(" ", m.group(1)).strip()
            # Wrapped over two lines: "...Science\nand Numerical Simulation", "...Computers in\nSimulation".
            prev = _WS_RE.sub(" ", text[: m.start(1)].rstrip().rsplit("\n", 1)[-1]).strip()
            if prev and (name.startswith(_CONTINUATION_WORDS) or (prev + " ").endswith(
                    tuple(" " + w for w in _CONTINUATION_WORDS))) and "sciencedirect" not in prev.lower():
                name = prev + " " + name
            low = name.lower()
            if 3 <= len(name) <= 120 and "contents list" not in low and "sciencedirect" not in low:
                return name
    m = _CITATION_LINE_RE.search(text)
    return _WS_RE.sub(" ", m.group(1)).strip() if m else None


def _abstract(text: str) -> str | None:
    m = _ABSTRACT_HDR_RE.search(text)
    if not m:
        return None
    body = text[m.end(): m.end() + ABSTRACT_MAX + 500]
    end = _ABSTRACT_END_RE.search(body)
    if end:
        body = body[: end.start()]
    body = _WS_RE.sub(" ", _dehyphen(body)).strip()[:ABSTRACT_MAX]
    return body if len(body) >= 100 else None


def _keep(keyword: str) -> str | None:
    kw = _WS_RE.sub(" ", _BULLET_RE.sub("", keyword)).strip().rstrip(".;,").strip()
    if len(kw) <= 2 or len(kw) > KEYWORD_MAX_CHARS or len(kw.split()) > 12:
        return None
    return kw


def _keywords(text: str) -> list[str]:
    m = _KEYWORDS_HDR_RE.search(text)
    if not m:
        return []
    lines = _dehyphen(text[m.end(): m.end() + 3000]).replace("\f", "\n").split("\n")
    raw: list[str] = []
    if lines[0].strip():
        # Inline: `Keywords: a; b; c.` continued while a line ends with a separator.
        joined = lines[0].rstrip()
        for line in lines[1:]:
            if not joined.endswith((";", ",", "-")) or _KEYWORD_STOP_RE.match(line.strip()):
                break
            joined += ("" if joined.endswith("-") else " ") + line.strip()
        sep = ";" if ";" in joined else ","
        raw = joined.split(sep)
    else:
        # One keyword per line until a header, a blank after the list, or prose.
        # A line ending in a hyphen or an open bracket wraps onto the next.
        # (Soft hyphens are already gone, so a trailing "-" is a real one and stays.)
        pending = ""
        for line in lines[1:]:
            s = line.strip()
            if pending:
                s = pending + ("" if pending.endswith("-") else " ") + s
                pending = ""
            if len(s) <= KEYWORD_MAX_CHARS and (s.endswith("-") or s.count("(") > s.count(")")):
                pending = s
                continue
            if not s:
                if raw:
                    break
                continue
            if _KEYWORD_STOP_RE.match(s) or len(s) == 1:      # len 1: a letter of a vertical header
                break
            if len(s) > KEYWORD_MAX_CHARS or len(s.split()) > 12:
                break
            # Keywords in a capitalized list start uppercase; a lowercase line continues the last one.
            if raw and s[0].islower() and raw[0][:1].isupper() and len(raw[-1]) + len(s) < KEYWORD_MAX_CHARS:
                raw[-1] = raw[-1].rstrip() + " " + s
                continue
            raw.extend(re.split(r"[;•·]", s))
            if len(raw) >= MAX_KEYWORDS:
                break
    out, seen = [], set()
    for k in raw:
        kw = _keep(k)
        if kw and kw.lower() not in seen:
            seen.add(kw.lower())
            out.append(kw)
    return out[:MAX_KEYWORDS]


def parse_first_page(text: str, doi: str | None = None, name: str | None = None) -> ArticleMeta:
    """name: the download name (`Title-cut-at-50-chars_2021_Journal`), whose
    year is the last resort. Not documents.title: that can be the full title
    (`studyapp titles`), and a year in a title ("... GLOBOCAN 2022") is not
    the article's."""
    meta = ArticleMeta()
    meta.journal = _journal(text)
    doi_m = _ELSEVIER_DOI_RE.match((doi or "").lower())
    if doi_m:
        meta.journal_code = doi_m.group(1)
    meta.received = _date(_RECEIVED_RE, text)
    meta.accepted = _date(_ACCEPTED_RE, text)
    meta.abstract = _abstract(text)
    meta.keywords = _keywords(text)

    # Year: the DOI's (Elsevier assigns it at acceptance), else the citation
    # line's, else acceptance or receipt, else one in the download name.
    cite = _CITATION_LINE_RE.search(text)
    title_year = _YEAR_RE.search(name or "")
    for candidate in (doi_m and doi_m.group(2), cite and cite.group(2),
                      meta.accepted and meta.accepted[:4], meta.received and meta.received[:4],
                      title_year and title_year.group(1)):
        if candidate and 1900 <= int(candidate) <= 2100:
            meta.year = int(candidate)
            break
    return meta


@dataclass
class MetaResult:
    parsed: int = 0
    unchanged: int = 0
    with_journal: int = 0
    with_keywords: int = 0
    with_abstract: int = 0


def _first_page(conn: sqlite3.Connection, doc_id: str) -> str:
    row = conn.execute("SELECT text FROM pages WHERE doc_id = ? AND page_no = 1", (doc_id,)).fetchone()
    if row:
        return row[0]
    # Fallback text (no pages): the opening of the document stands in for page 1.
    row = conn.execute("SELECT substr(text, 1, 6000) FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()
    return row[0] if row else ""


def write_meta(conn: sqlite3.Connection, doc_id: str, meta: ArticleMeta) -> None:
    conn.execute(
        "INSERT INTO article_meta(doc_id, journal, journal_code, year, received, accepted, abstract) "
        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(doc_id) DO UPDATE SET journal = excluded.journal, "
        "journal_code = excluded.journal_code, year = excluded.year, received = excluded.received, "
        "accepted = excluded.accepted, abstract = excluded.abstract",
        (doc_id, meta.journal, meta.journal_code, meta.year, meta.received, meta.accepted, meta.abstract),
    )
    # Keep rows (and any concept_id M1 has set) for keywords still present.
    current = {k for (k,) in conn.execute("SELECT raw_keyword FROM doc_keywords WHERE doc_id = ?", (doc_id,))}
    for gone in current - set(meta.keywords):
        conn.execute("DELETE FROM doc_keywords WHERE doc_id = ? AND raw_keyword = ?", (doc_id, gone))
    conn.executemany("INSERT OR IGNORE INTO doc_keywords(doc_id, raw_keyword) VALUES (?, ?)",
                     [(doc_id, k) for k in meta.keywords])


def enrich_meta(conn: sqlite3.Connection, *, force: bool = False, progress=None) -> MetaResult:
    """Parse every article whose text changed since it was last parsed."""
    result = MetaResult()
    names: dict[str, str] = {}
    for doc_id, name in conn.execute("SELECT doc_id, name FROM file_names ORDER BY doc_id, source = 'articles' DESC, seq"):
        names.setdefault(doc_id, clean_title(name))
    rows = conn.execute(
        "SELECT d.doc_id, d.doi, t.text_sha256, s.text_sha256 FROM documents d "
        "JOIN doc_text t USING (doc_id) "
        "LEFT JOIN stage_state s ON s.doc_id = d.doc_id AND s.stage = ? "
        "WHERE d.kind = 'article' AND d.text_status = 'ok' ORDER BY d.doc_id", (STAGE,)
    ).fetchall()
    todo = []
    for doc_id, doi, sha, done_sha in rows:
        if not force and sha == done_sha:
            result.unchanged += 1
        else:
            todo.append((doc_id, doi, sha))
    for i, (doc_id, doi, sha) in enumerate(todo, 1):
        meta = parse_first_page(_first_page(conn, doc_id), doi, names.get(doc_id))
        write_meta(conn, doc_id, meta)
        conn.execute("INSERT INTO stage_state(doc_id, stage, text_sha256) VALUES (?,?,?) "
                     "ON CONFLICT(doc_id, stage) DO UPDATE SET text_sha256 = excluded.text_sha256",
                     (doc_id, STAGE, sha))
        conn.commit()
        result.parsed += 1
        result.with_journal += meta.journal is not None
        result.with_keywords += bool(meta.keywords)
        result.with_abstract += meta.abstract is not None
        if progress and (i % 500 == 0 or i == len(todo)):
            progress(i, len(todo))
    return result
