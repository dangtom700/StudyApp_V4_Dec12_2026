"""Split a document's text into ~1,000-word chunks, no overlap, with character offsets.

V2 used 30% overlap, which inflates counts and gains nothing for tagging
(docs/architecture.md L1). Offsets point into doc_text.text, so a chunk's text is
always text[char_start:char_end].
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass

from studyapp.config import CHUNK_MIN_TAIL_WORDS, CHUNK_WORDS

_WORD_RE = re.compile(r"\S+")


@dataclass(frozen=True)
class Chunk:
    seq: int
    char_start: int
    char_end: int
    n_tokens: int  # whitespace word count


def chunk_text(
    text: str,
    words_per_chunk: int = CHUNK_WORDS,
    min_tail_words: int = CHUNK_MIN_TAIL_WORDS,
) -> list[Chunk]:
    """Consecutive chunks of `words_per_chunk` words. A last chunk shorter than
    `min_tail_words` is merged into the one before it, so no chunk is a stub
    (except a whole document that is itself short)."""
    spans = [(m.start(), m.end()) for m in _WORD_RE.finditer(text)]
    if not spans:
        return []

    bounds = list(range(0, len(spans), words_per_chunk))
    if len(bounds) > 1 and len(spans) - bounds[-1] < min_tail_words:
        bounds.pop()

    chunks = []
    for seq, first in enumerate(bounds):
        last = (bounds[seq + 1] if seq + 1 < len(bounds) else len(spans)) - 1
        chunks.append(Chunk(seq, spans[first][0], spans[last][1], last - first + 1))
    return chunks


def page_starts(pages: list[str], sep_len: int) -> list[int]:
    """Character offset where each page begins in `sep.join(pages)`."""
    starts, pos = [], 0
    for page in pages:
        starts.append(pos)
        pos += len(page) + sep_len
    return starts


def page_span(chunk: Chunk, starts: list[int]) -> tuple[int, int]:
    """1-based (page_start, page_end) of the pages a chunk's characters fall on."""
    return bisect_right(starts, chunk.char_start), bisect_right(starts, chunk.char_end - 1)
