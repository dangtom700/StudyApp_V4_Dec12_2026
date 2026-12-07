"""Acronym definitions from article text (docs/architecture.md L2 step 3).

Schwartz & Hearst (2003), "A simple algorithm for identifying abbreviation
definitions in biomedical text": for every `long form (SHORT)`, the long form
is the shortest run of preceding words, within the sentence, whose letters
contain SHORT's characters in order, the first one starting a word.

    "...proton exchange membrane fuel cells (PEMFCs) are..."
        -> ("pemfc", "proton exchange membrane fuel cell")

Only the opening of each article is read (abstract, nomenclature and
introduction, where acronyms are defined). Pairs are counted once per
article: (short, long key) -> number of articles.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass

from studyapp.vocab.normalize import acronym_key, label_key

READ_CHARS = 40_000
_PAREN_RE = re.compile(r"\(([^()]{2,12})\)")
_SENTENCE_START_RE = re.compile(r"(?:[.;:!?]\s|\(|\[|\n\n)")


def best_long_form(short: str, candidate: str) -> str | None:
    """The Schwartz-Hearst match of `short` at the end of `candidate`."""
    s, c = len(short) - 1, len(candidate) - 1
    while s >= 0:
        ch = short[s].lower()
        if not ch.isalnum():
            s -= 1
            continue
        # The first character of the short form must start a word.
        while c >= 0 and (candidate[c].lower() != ch or (s == 0 and c > 0 and candidate[c - 1].isalnum())):
            c -= 1
        if c < 0:
            return None
        c -= 1
        s -= 1
    start = candidate.rfind(" ", 0, c + 1) + 1
    return candidate[start:].strip()


def find_pairs(text: str) -> list[tuple[str, str, str]]:
    """[(short key, long key, long surface)] defined in `text`."""
    text = re.sub(r"\xad\s*", "", text)
    text = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", text)    # a word broken at a line end
    text = re.sub(r"\s+", " ", text)
    out = []
    for m in _PAREN_RE.finditer(text):
        raw_short = m.group(1).strip()
        if len(raw_short.split()) > 2 or not raw_short[:1].isalnum() or not re.search(r"[A-Za-z]", raw_short):
            continue
        short = acronym_key(raw_short, strict=True)
        if not short or not any(ch.isupper() for ch in raw_short):
            continue
        before = text[max(0, m.start() - 200): m.start()].rstrip()
        bounds = list(_SENTENCE_START_RE.finditer(before))
        if bounds:
            before = before[bounds[-1].end():]
        n_letters = len(re.sub(r"[^A-Za-z0-9]", "", raw_short))
        words = before.split()[-min(n_letters + 5, n_letters * 2):]
        long_form = best_long_form(raw_short.rstrip("s") if raw_short[:-1].isupper() else raw_short, " ".join(words))
        if not long_form or len(long_form) <= len(raw_short) or raw_short.lower() in long_form.lower().split():
            continue
        if len(long_form.split()) < 2 and len(raw_short) > 2:
            continue                       # "Hydrogen (H2)" style: a formula, not an expansion
        key = label_key(long_form)
        if key and len(key) > len(short):
            out.append((short, key, long_form))
    return out


@dataclass
class AcronymTable:
    """short -> {long key: articles}, plus the commonest surface of each long key."""
    counts: dict[str, Counter]
    surface: dict[str, str]

    def dominant(self, short: str, min_docs: int = 3, min_share: float = 0.5) -> str | None:
        """The long form `short` stands for, if one clearly dominates."""
        c = self.counts.get(short)
        if not c:
            return None
        long_key, n = c.most_common(1)[0]
        return long_key if n >= min_docs and n >= min_share * sum(c.values()) else None


def collect(conn: sqlite3.Connection, progress=None) -> AcronymTable:
    counts: dict[str, Counter] = defaultdict(Counter)
    surfaces: dict[str, Counter] = defaultdict(Counter)
    ids = [d for (d,) in conn.execute(
        "SELECT doc_id FROM documents WHERE kind = 'article' AND text_status = 'ok' ORDER BY doc_id")]
    for i, doc_id in enumerate(ids, 1):
        (text,) = conn.execute("SELECT substr(text, 1, ?) FROM doc_text WHERE doc_id = ?", (READ_CHARS, doc_id)).fetchone()
        seen = set()
        for short, key, surface in find_pairs(text):
            surfaces[key][surface.lower()] += 1
            if (short, key) not in seen:
                seen.add((short, key))
                counts[short][key] += 1
        if progress and (i % 1000 == 0 or i == len(ids)):
            progress(i, len(ids))
    return AcronymTable(dict(counts), {k: c.most_common(1)[0][0] for k, c in surfaces.items()})
