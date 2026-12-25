"""Document identity: SHA-256 ids, DOIs, titles and the provisional kind.

doc_id is the SHA-256 of the PDF bytes; DOI and ISBN are attributes, never keys
(docs/architecture.md L1). The DOI helpers are ported from V3
src/modules/extract_text.py.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from studyapp.config import BOOK_MIN_PAGES

# A DOI ends at white space, quotes, brackets, separators, and at control or invisible
# format characters: PDFs leave a backspace (U+0008) or a direction mark after some DOIs,
# and `\s` matches neither (BMJ's PRISMA 2020 page 1; 3,604 cited DOIs, 2026-12-22).
DOI_RE = re.compile(r'10\.\d{4,9}/[^\s"<>,;\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]+')

# Registrant prefixes whose DOIs name a funder, a dataset or a code archive:
# things an article cites on its first page, never the article itself.
NON_ARTICLE_DOI_PREFIXES = frozenset({
    "10.13039",  # Crossref Funder Registry
    "10.54499",  # FCT (Portugal) grant DOIs
    "10.5281",   # Zenodo
    "10.6084",   # figshare
    "10.5061",   # Dryad
    "10.17632",  # Mendeley Data
    "10.17605",  # OSF
    "10.24433",  # Code Ocean
    "10.7910",   # Harvard Dataverse
})
# "⟩" comes from HAL cover pages, which print DOIs as ⟨10.xxx/yyy⟩.
_CLOSERS = {")": "(", "]": "[", "}": "{", "⟩": "⟨"}

# V2 appends _YY_MM_DD_HH_MM_SS to names it has seen before; a browser adds
# " (1)" to a repeated download, before or after that stamp.
_V2_SUFFIX_RE = re.compile(r"(?:\s*\(\d+\))?_\d{2}_\d{2}_\d{2}_\d{2}_\d{2}_\d{2}(?:\s*\(\d+\))?$")
_COPY_SUFFIX_RE = re.compile(r"\s*\(\d+\)$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_sha256(value: str) -> bool:
    return bool(_SHA256_RE.match(value))


def clean_doi(raw: str) -> str:
    """Strip a trailing period or `#` (ASME prints `@DOI: 10.1115/1.1648308#`), or a
    closing bracket that the DOI didn't open. Balanced brackets stay:
    10.1016/S0013-4686(24)00377-3 contains them."""
    doi = raw
    while doi:
        last = doi[-1]
        if last in ".#" or (last in _CLOSERS and doi.count(last) > doi.count(_CLOSERS[last])):
            doi = doi[:-1]
        else:
            break
    return doi


def is_article_doi(doi: str) -> bool:
    return (doi.split("/", 1)[0] not in NON_ARTICLE_DOI_PREFIXES and clean_doi(doi) == doi
            and DOI_RE.fullmatch(doi) is not None)      # a DOI stored with a control character: misread


# Elsevier's corrigenda, errata, withdrawal notices, comments and republished papers name
# the paper they belong to: `DOI of original article: https://doi.org/10.1016/...`.
ORIGINAL_ARTICLE = "DOI of original article"
_ORIGINAL_DOI_RE = re.compile(ORIGINAL_ARTICLE + r":?\s*(?:https?://(?:dx\.)?doi\.org/|doi:)?\s*(" + DOI_RE.pattern + ")", re.I)

_NOTICE_RE = re.compile(
    r"^\W*(?:(?:corrigend(?:um|a)|errat(?:um|a)|addendum)\b(?:\W+(?:to|for)\b|\W*:|\W*$)"
    r"|(?:(?:author|publisher)\W?s?\W+)?correction(?:\W+to\b|\W*:)"
    r"|(?:withdrawal|retraction)\W+not(?:e|ice)\b)", re.I)


def is_notice(title: str | None) -> bool:
    """Does a title or download name say this is a notice about another paper (a
    corrigendum, erratum, withdrawal...) rather than the paper itself?"""
    return bool(title and _NOTICE_RE.match(title))


def original_dois(text: str) -> set[str]:
    """The DOIs (lowercase) that `text` marks as the original article's."""
    return {clean_doi(m.group(1)).lower() for m in _ORIGINAL_DOI_RE.finditer(text)}


def find_article_doi(text: str) -> str | None:
    """The first DOI in `text` that can name an article, or None. A DOI cut short by a
    line break (`10.1016/j.jbusres.` then `2026.116609` on the next line) is passed over:
    it names no paper, or every paper of a journal.

    Where a DOI is marked as the original article's, the document's own is another one of
    the same registrant (before the marker or after it; a notice may quote other DOIs too).
    None if there is none: with the original's DOI, a corrigendum stood for the paper, and
    dedupe deleted the paper as its copy (2026-12-19)."""
    from studyapp.corpus.citations import is_stub          # here: citations imports this module

    originals = original_dois(text)
    registrants = {d.split("/", 1)[0] for d in originals}
    for match in DOI_RE.finditer(text):
        doi = clean_doi(match.group(0))
        if originals and (doi.lower() in originals or doi.split("/", 1)[0] not in registrants):
            continue
        if is_article_doi(doi) and not is_stub(doi.lower()):
            return doi
    return None


# arXiv stamps the left margin of page 1 of every PDF it serves with the paper's id,
# version and category: `arXiv:1706.03762v7  [cs.CL]  2 Aug 2023`. The version and
# the bracketed category tell the stamp from a reference to some other preprint.
_ARXIV_STAMP_RE = re.compile(r"arXiv:(\d{4}\.\d{4,5}|[a-z][a-z-]*(?:\.[A-Z]{2})?/\d{7})v\d+\s*\[[A-Za-z.-]+\]")
ARXIV_DOI_PREFIX = "10.48550/arxiv."


def arxiv_doi(text: str) -> str | None:
    """The DOI arXiv gives the preprint whose stamp is in `text` (DataCite's: Crossref
    doesn't know it), or None."""
    m = _ARXIV_STAMP_RE.search(text)
    return ARXIV_DOI_PREFIX + m.group(1).lower() if m else None


def page1_doi(text: str) -> str | None:
    """A document's own DOI as page 1 shows it: a printed DOI, else arXiv's from its stamp.
    Ingest stores it; `studyapp crossref` reads page 1 again when this rule changes
    (corpus/doi_match.py). Dedupe and the retraction check keep to printed DOIs."""
    return find_article_doi(text) or arxiv_doi(text)


def clean_title(original_name: str) -> str:
    """`Internal Swelling Reactions in Concrete_26_11_03_19_07_20.pdf`
    -> `Internal Swelling Reactions in Concrete`."""
    stem = Path(original_name).stem if original_name.lower().endswith(".pdf") else original_name
    return _COPY_SUFFIX_RE.sub("", _V2_SUFFIX_RE.sub("", stem)).strip()


# ScienceDirect download names: the title with hyphens for spaces, cut at about
# 50-60 characters, then the year and a cut journal name:
# `Hybrid-control-of-a-parallel-platform-based-on-pneumatic-a_2013_Control-Engi`.
DOWNLOAD_NAME_RE = re.compile(r"^(?P<title>[^\s_]+(?:_[^\s_]+)*?)_(?P<year>(?:19|20)\d{2})_(?P<journal>[^\s]*)$")
_SQUASH_RE = re.compile(r"[^0-9a-z]")
COMPLETES_MIN_RATIO = 0.9


def download_title(name: str) -> str | None:
    """The (possibly cut) title part of a ScienceDirect download name, or None."""
    m = DOWNLOAD_NAME_RE.match(name.strip())
    return m["title"] if m else None


def completes(name: str, title: str) -> bool:
    """Is `title` the full version of the title cut off in download name `name`?
    Compared without case, spaces or punctuation (the name turns `Al2O3/LiAlO2:`
    into `Al2O3-LiAlO2-`): the name's title part must match the start of `title`
    (>= 90% similar, for dropped symbols such as Greek letters)."""
    from difflib import SequenceMatcher
    part = download_title(name)
    if part is None:
        return False
    n, t = _SQUASH_RE.sub("", part.lower()), _SQUASH_RE.sub("", title.lower())
    if len(n) < 8 or len(t) < len(n) - 2:
        return False
    return SequenceMatcher(None, n, t[:len(n)]).ratio() >= COMPLETES_MIN_RATIO


def provisional_kind(doi: str | None, page_count: int | None) -> str:
    """kind of a PDF in the articles folder (the books folder: 'book', but see pdf._file_papers).
    Not decided by folder alone (some V3 "articles" were books, e.g. an
    837-page file with no DOI): a DOI means article;
    otherwise a long file is a book."""
    if doi:
        return "article"
    return "book" if page_count and page_count >= BOOK_MIN_PAGES else "article"
