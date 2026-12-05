"""Where in a document a query hit matches: the best chunk, its page, a snippet.

The index ranks whole documents; for a 600-page book that leaves the reader
to find the relevant part. Here every chunk of a hit is scored with the
index's own weighting -- sublinear TF-IDF over the index vocabulary,
L2-normalized, dotted with the prompt vector -- and the best chunk's best
sentence (the one carrying the most prompt weight) becomes the snippet. The
page is the snippet's own: pages are joined by \\f in doc_text, so it is the
number of page breaks before it, plus one. Documents with no page breaks
(V2/V3 fallback text) report the chunk number instead.

Reference lists are skipped: they are dense with exactly the query's terms
("...proton exchange membrane fuel cell, Int. J. Hydrogen Energy...") and
won the snippet for half of a trial's top 20. A chunk is a reference list
when citation markers (`et al.`, `2019;`, `doi`, `6 (2) :`, `pp. 12`) reach
REF_DENSITY per 1,000 words: measured on 400 articles, that catches ~99% of
chunks after a "References" heading and ~2.5% of body chunks.
"""
from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass

import numpy as np

from studyapp.text import tokenize
from studyapp.use.query import Index

SNIPPET_CHARS = 240
REF_DENSITY = 30.0      # citation markers per 1,000 words
TITLE_BLOCK_CHARS = 800  # title, authors, affiliations: the start of page 1
_REF_MARK_RE = re.compile(
    r"\bet al\.|\b(?:19|20)\d{2}\b[;,).]|\bdoi\b|https?://doi|\b\d+\s*\(\d+\)\s*[,:]|\bpp\.\s*\d|\bVol\.|\bJ\.\s")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\f|\n\s*\n")
_WS_RE = re.compile(r"\s+")


@dataclass
class Passage:
    chunk_seq: int
    page: int | None            # the snippet's page; None when the text has no pages
    page_start: int | None      # the chunk's page span
    page_end: int | None
    score: float
    snippet: str


def _chunk_score(text: str, index: Index, weights: dict[int, float]) -> float:
    dot = norm2 = 0.0
    for stem, f in tokenize(text).items():
        c = index.col.get(stem)
        if c is None:
            continue
        w = (1 + math.log(f)) * float(index.idf[c])
        norm2 += w * w
        dot += w * weights.get(c, 0.0)
    return dot / math.sqrt(norm2) if norm2 else 0.0


def is_reference_text(text: str) -> bool:
    words = len(text.split())
    return bool(words) and len(_REF_MARK_RE.findall(text)) * 1000 / words >= REF_DENSITY


def _sentences(text: str):
    pos = 0
    for m in _SENT_SPLIT_RE.finditer(text):
        if m.start() > pos:
            yield pos, m.start()
        pos = m.end()
    if pos < len(text):
        yield pos, len(text)


def _snippet(sentence: str, index: Index, weights: dict[int, float]) -> str:
    words = _WS_RE.sub(" ", sentence.replace("\xad", "")).strip().split(" ")
    text = " ".join(words)
    if len(text) <= SNIPPET_CHARS:
        return text
    # Too long (a run-on, a table): start a few words before the first match.
    first = 0
    for i, word in enumerate(words):
        if any(index.col.get(s) in weights for s in tokenize(word)):
            first = max(0, i - 4)
            break
    out = " ".join(words[first:])
    cut = out[:SNIPPET_CHARS].rsplit(" ", 1)[0]
    return ("… " if first else "") + cut + " …"


def best_passage(conn: sqlite3.Connection, index: Index, q: np.ndarray, doc_id: str) -> Passage | None:
    """The chunk of `doc_id` closest to the prompt vector `q`, or None if no
    chunk shares a term with it."""
    weights = {int(c): float(q[c]) for c in np.flatnonzero(q)}
    if not weights:
        return None
    row = conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()
    if not row:
        return None
    text = row[0]
    chunks = conn.execute(
        "SELECT seq, char_start, char_end, page_start, page_end FROM chunks WHERE doc_id = ? ORDER BY seq", (doc_id,)
    ).fetchall()
    body = [c for c in chunks if not is_reference_text(text[c[1]:c[2]])] or chunks
    best = None
    for seq, start, end, p0, p1 in body:
        score = _chunk_score(text[start:end], index, weights)
        if best is None or score > best[0]:
            best = (score, seq, start, end, p0, p1)
    if best is None or best[0] <= 0:
        return None
    score, seq, start, end, p0, p1 = best

    chunk = text[start:end]
    top, top_span = -1.0, (0, len(chunk))
    for s, e in _sentences(chunk):
        weight = sum(weights.get(index.col.get(stem, -1), 0.0) for stem in tokenize(chunk[s:e]))
        if len(_REF_MARK_RE.findall(chunk[s:e])) >= 2:
            weight *= 0.1      # a reference entry inside a mixed chunk: only if nothing else matches
        if start + s < TITLE_BLOCK_CHARS:
            weight *= 0.1      # the title and authors, already shown above the snippet
        if weight > top:
            top, top_span = weight, (s, e)
    s, e = top_span
    page = text.count("\f", 0, start + s) + 1 if p0 is not None else None
    return Passage(seq, page, p0, p1, score, _snippet(chunk[s:e], index, weights))
