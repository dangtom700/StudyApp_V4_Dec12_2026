"""DOIs cited by each document's text: the citation graph and the reading list.

Extracted from doc_text of every document (books cite DOIs too) and stored
as (src_doc, cited_doi, ref_text). A citation is resolved to a library
document at query time by DOI, so a paper added later links up without
re-parsing anything:

- `cites(conn, doc_id)` / `cited_by(conn, doc_id)`: links inside the library.
- `missing(conn, min_citers)`: DOIs cited by several library documents that
  the library doesn't have, each labelled with the citing reference's own
  text (offline: no Crossref lookup).

PDF text wraps long DOIs across lines (`https://doi.org/10.1016/j.` NL
`ijhydene.2021.03.117`). They are rejoined first, but only where the
continuation can be part of a DOI: after a trailing `.`, a capital letter
starts the next reference's author (`...114274.` NL `Huang, X.`), and
measured on 1,500 articles that was ~40% of all candidate joins.

Incremental per document (stage_state 'citations').
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from studyapp.ingest.identity import DOI_RE, clean_doi, is_article_doi

STAGE = "citations"
CITATIONS_VERSION = 5      # part of the stage marker: bump to re-parse every document
REF_TEXT_MAX = 300
_LOOKBACK = 400

# Head: a DOI cut after `.`, `/`, `-`, `_`, `(`, or right after ASCE's `(ASCE)`.
_WRAP_RE = re.compile(
    r'(10\.\d{4,9}/(?:\([A-Za-z]+\)|[^\s"<>]*[./\-_(]))[ \t]*\r?\n[ \t]*([0-9A-Za-z(][^\s"<>\[]*)')
# A DOI whose next line starts with its own `-` (`10.1007/978-3 ` NL `-030-13068-8_131`):
# no reference starts with a hyphen, so the head may end in anything.
_DASH_WRAP_RE = re.compile(r'(10\.\d{4,9}/[^\s"<>]*[0-9A-Za-z])[ \t]*\r?\n[ \t]*(-[0-9A-Za-z][^\s"<>\[]*)')
# A soft hyphen (U+00AD) inside a DOI, mostly where a line break split it
# (`10.1007/978` SHY NL `3-030-...`). Same rule as the U+2010 hyphens below:
# after a letter (or a `-`) a break (dropped), otherwise the DOI's own `-`. Without this
# the DOI ended at the soft hyphen and one cut stem pooled many different books.
_SOFT_HYPHEN_RE = re.compile(r'(10\.\d{4,9}/[^\s"<>\xad]+)\xad(?:[ \t]*\r?\n[ \t]*)?(?=[0-9A-Za-z(])')
_BRACKET_ONLY_RE = re.compile(r"^\([a-z]+\)$", re.I)
_STUB_END = (".", "(", "-", "/", ":", "_")
# Where a reference starts: `[12]`, a line starting `12.`, or (author-year style) the previous DOI.
_REF_BOUNDARY_RE = re.compile(r"\[\d{1,4}\]|\n[ \t]*\d{1,4}\.[ \t]")
_DOI_PREFIX_TAIL_RE = re.compile(r"(?i)(?:https?://(?:dx\.)?doi\.org/|doi\s*:?\s*)$")
_WS_RE = re.compile(r"\s+")
# Zero-width characters some publishers put inside DOIs to allow line breaks
# (10.1038/<ZWSP>s41<ZWSP>586...); regex \s doesn't match them.
_ZERO_WIDTH_RE = re.compile("[" + "".join(map(chr, (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF))) + "]")
# Book typesetters use U+2010/U+2011 both for a DOI's own hyphens (978-1-4939...)
# and for hyphens inserted at a line break (j.heli-NL-yon). After a letter it is
# a break (journal codes have no hyphens): dropped. Otherwise it becomes "-".
_UNICODE_HYPHENS = "".join(map(chr, (0x2010, 0x2011)))
_LETTER_BREAK_HYPHEN_RE = re.compile(rf"(?<=[A-Za-z])[{_UNICODE_HYPHENS}][ \t]*\r?\n[ \t]*")
_HYPHEN_TABLE = str.maketrans({ch: "-" for ch in _UNICODE_HYPHENS})


def _join(m: re.Match) -> str:
    head, tail = m.group(1), m.group(2)
    if head.endswith(".") and tail[0].isupper():
        return m.group(0)                         # complete DOI, then the next reference
    if tail.lower().startswith(("doi", "http", "www")):
        return m.group(0)                         # the next DOI, not a continuation
    return head + tail


def dewrap(text: str) -> str:
    """Rejoin DOIs broken across lines (a DOI can wrap more than once)."""
    for _ in range(3):
        joined = _DASH_WRAP_RE.sub(r"\1\2", _WRAP_RE.sub(_join, text))
        if joined == text:
            break
        text = joined
    return text


def _soft_hyphens(text: str) -> str:
    """Soft hyphens inside DOIs: dropped after a letter or a hyphen (some typesetters put
    one after the DOI's own `-`: `s12010-018-` SHY `2838`), `-` otherwise. A DOI can hold several."""
    for _ in range(5):
        joined = _SOFT_HYPHEN_RE.sub(
            lambda m: m[1] if m[1][-1].isalpha() or m[1][-1] in "-" + _UNICODE_HYPHENS else m[1] + "-", text)
        if joined == text:
            break
        text = joined
    return text


def is_stub(doi: str) -> bool:
    """A DOI cut short by a line break that couldn't be rejoined:
    `10.1016/j`, `10.1061/(asce`, `10.1061/(asce)`, `10.1023/a:`."""
    suffix = doi.split("/", 1)[1] if "/" in doi else ""
    return (len(suffix) < 4 or doi.endswith(_STUB_END) or doi.count("(") != doi.count(")") or "\xad" in doi
            or bool(_BRACKET_ONLY_RE.match(suffix))
            or not any(ch.isdigit() for ch in suffix))     # 10.1371/journal, 10.1016/j.jclepro


@dataclass
class Citation:
    doi: str
    ref_text: str


def extract_citations(text: str, own_doi: str | None = None) -> list[Citation]:
    """Distinct DOIs cited in `text`, in order of first appearance, each with
    the text of the reference it ends (<= REF_TEXT_MAX chars)."""
    text = _soft_hyphens(_ZERO_WIDTH_RE.sub("", text))
    text = dewrap(_LETTER_BREAK_HYPHEN_RE.sub("", text).translate(_HYPHEN_TABLE))
    own = (own_doi or "").lower()
    out: dict[str, Citation] = {}
    prev_end = 0
    for m in DOI_RE.finditer(text):
        doi = clean_doi(m.group(0)).lower()
        start = m.start()
        window_start = max(prev_end, start - _LOOKBACK)
        prev_end = m.end()
        if doi == own or doi in out or not is_article_doi(doi) or is_stub(doi):
            continue
        window = text[window_start:start]
        bounds = list(_REF_BOUNDARY_RE.finditer(window))
        if bounds:
            window = window[bounds[-1].end():]
        window = _DOI_PREFIX_TAIL_RE.sub("", window.rstrip())
        ref = _WS_RE.sub(" ", window.replace("\xad", "")).strip(" .,;")
        out[doi] = Citation(doi, ref[:REF_TEXT_MAX])
    return list(out.values())


@dataclass
class CitationResult:
    parsed: int = 0
    unchanged: int = 0
    citations: int = 0


def enrich_citations(conn: sqlite3.Connection, *, force: bool = False, progress=None) -> CitationResult:
    result = CitationResult()
    rows = conn.execute(
        "SELECT d.doc_id, d.doi, t.text_sha256, s.text_sha256 FROM documents d "
        "JOIN doc_text t USING (doc_id) "
        "LEFT JOIN stage_state s ON s.doc_id = d.doc_id AND s.stage = ? "
        "WHERE d.text_status = 'ok' ORDER BY d.doc_id", (STAGE,)
    ).fetchall()
    todo = []
    for doc_id, doi, sha, done_sha in rows:
        if not force and f"{sha}/v{CITATIONS_VERSION}" == done_sha:
            result.unchanged += 1
        else:
            todo.append((doc_id, doi, sha))
    for i, (doc_id, doi, sha) in enumerate(todo, 1):
        (text,) = conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()
        found = extract_citations(text, doi)
        conn.execute("DELETE FROM citations WHERE src_doc = ?", (doc_id,))
        conn.executemany("INSERT INTO citations(src_doc, cited_doi, ref_text) VALUES (?,?,?)",
                         [(doc_id, c.doi, c.ref_text) for c in found])
        conn.execute("INSERT INTO stage_state(doc_id, stage, text_sha256) VALUES (?,?,?) "
                     "ON CONFLICT(doc_id, stage) DO UPDATE SET text_sha256 = excluded.text_sha256",
                     (doc_id, STAGE, f"{sha}/v{CITATIONS_VERSION}"))
        conn.commit()
        result.parsed += 1
        result.citations += len(found)
        if progress and (i % 500 == 0 or i == len(todo)):
            progress(i, len(todo))
    return result


# --- queries -----------------------------------------------------------------

@dataclass
class Linked:
    doc_id: str
    kind: str
    title: str | None
    doi: str


def cites(conn: sqlite3.Connection, doc_id: str) -> list[Linked]:
    """Library documents that `doc_id` cites."""
    return [Linked(*r) for r in conn.execute(
        "SELECT DISTINCT d.doc_id, d.kind, d.title, c.cited_doi FROM citations c "
        "JOIN documents d ON lower(d.doi) = c.cited_doi "
        "WHERE c.src_doc = ? AND d.doc_id != ? ORDER BY d.title", (doc_id, doc_id))]


def cited_by(conn: sqlite3.Connection, doc_id: str) -> list[Linked]:
    """Library documents whose text cites `doc_id`'s DOI."""
    row = conn.execute("SELECT lower(doi) FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    if not row or not row[0]:
        return []
    return [Linked(*r) for r in conn.execute(
        "SELECT d.doc_id, d.kind, d.title, c.cited_doi FROM citations c "
        "JOIN documents d ON d.doc_id = c.src_doc "
        "WHERE c.cited_doi = ? AND d.doc_id != ? ORDER BY d.title", (row[0], doc_id))]


def cited_by_counts(conn: sqlite3.Connection, doc_ids: list[str]) -> dict[str, int]:
    """How many library documents cite each of `doc_ids` (by DOI)."""
    out: dict[str, int] = {}
    for doc_id in doc_ids:
        row = conn.execute(
            "SELECT count(DISTINCT c.src_doc) FROM documents d JOIN citations c ON c.cited_doi = lower(d.doi) "
            "WHERE d.doc_id = ? AND c.src_doc != d.doc_id", (doc_id,)).fetchone()
        out[doc_id] = row[0] if row else 0
    return out


@dataclass
class Missing:
    doi: str
    citers: int
    label: str          # a citing reference's text: the median-length one


def _median_label(texts: list[str]) -> str:
    """The longest reference text tends to have run back into the previous
    reference (author-year lists have no `[n]` to stop at); the median-length
    one is the clean citation."""
    texts = sorted((t for t in texts if t), key=len)
    return texts[len(texts) // 2] if texts else ""


def missing(conn: sqlite3.Connection, min_citers: int = 5, top: int | None = 50) -> list[Missing]:
    """DOIs cited by at least `min_citers` library documents and not in the library."""
    rows = conn.execute(
        # NOT IN builds the library's DOI set once; a correlated NOT EXISTS was
        # planned as a full index scan per citation (minutes at 900k citations).
        # count(*), not count(DISTINCT src_doc): (src_doc, cited_doi) is the key,
        # so they are equal, and count(*) is answered from the covering index
        # citations_doi alone (1 s instead of 17 s at 950k citations).
        "SELECT c.cited_doi, count(*) AS n FROM citations c "
        "WHERE c.cited_doi NOT IN (SELECT lower(doi) FROM documents WHERE doi IS NOT NULL) "
        "GROUP BY c.cited_doi HAVING n >= ? ORDER BY n DESC, c.cited_doi"
        + (" LIMIT ?" if top else ""),
        (min_citers, top) if top else (min_citers,),
    ).fetchall()
    return [Missing(doi, n, _median_label([t for (t,) in conn.execute(
                "SELECT ref_text FROM citations WHERE cited_doi = ?", (doi,))]))
            for doi, n in rows]
