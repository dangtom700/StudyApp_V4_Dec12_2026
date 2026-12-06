"""Document identity: SHA-256 ids, DOIs, titles and the provisional kind.

doc_id is the SHA-256 of the PDF bytes; DOI and ISBN are attributes, never keys
(ARCHITECTURE.md L1). The DOI helpers are ported from V3
src/modules/extract_text.py.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from studyapp.config import BOOK_MIN_PAGES

DOI_RE = re.compile(r'10\.\d{4,9}/[^\s"<>,;]+')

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

# V3 keys a no-DOI article as "sha256:<hash>" (extract_text.py sha_file_id).
V3_SHA_PREFIX = "sha256:"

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
    """Strip a trailing period, or a closing bracket that the DOI didn't open.
    Balanced brackets stay: 10.1016/S0013-4686(24)00377-3 contains them."""
    doi = raw
    while doi:
        last = doi[-1]
        if last == "." or (last in _CLOSERS and doi.count(last) > doi.count(_CLOSERS[last])):
            doi = doi[:-1]
        else:
            break
    return doi


def is_article_doi(doi: str) -> bool:
    return doi.split("/", 1)[0] not in NON_ARTICLE_DOI_PREFIXES and clean_doi(doi) == doi


def find_article_doi(text: str) -> str | None:
    """The first DOI in `text` that can name an article, or None."""
    for match in DOI_RE.finditer(text):
        doi = clean_doi(match.group(0))
        if is_article_doi(doi):
            return doi
    return None


def doi_from_v3_file_id(file_id: str) -> str | None:
    """V3's file_id is the article DOI, or sha256:<hash> when it found none."""
    return None if file_id.startswith(V3_SHA_PREFIX) else file_id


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


def provisional_kind(doi: str | None, in_v2: bool, page_count: int | None) -> str:
    """kind before M1 can look for a Keywords block. Not decided by corpus
    alone (HANDOFF.md gotcha 2): a DOI means article; otherwise a V2 file is a
    book; otherwise a long no-DOI V3 file is a book."""
    if doi:
        return "article"
    if in_v2:
        return "book"
    return "book" if page_count and page_count >= BOOK_MIN_PAGES else "article"
