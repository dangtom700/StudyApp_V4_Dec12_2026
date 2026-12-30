"""Stage 3: the sentences of the evidence that claim something.

A claim is one sentence of a document, word for word: its text is the
document's own text at start..end with whitespace collapsed and soft hyphens
removed (`clean`), and `verify` checks exactly that. Nothing is rewritten, so
its page and its citation can't be wrong.

Candidates are the sentences of each article's first chunk (the abstract) and
of the evidence chunks. Sentences that aren't prose, that list references or
that sit in the title block are left out; the rest score by their words'
closeness to what was asked (Evidence.asked), times cues: naming the subject, a
finding, a contribution or a number counts more; a hedge, a pointer to a figure,
a sentence that reports other people's work or a passage off the subject less.
"""
from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from dataclasses import dataclass

import numpy as np

from studyapp.synth.evidence import Evidence
from studyapp.text import tokenize
from studyapp.use.dossier import CONTRIB_RE, FINDING_RE
from studyapp.use.passages import _REF_MARK_RE
from studyapp.use.query import Index

PER_DOC = 4
MAX_CLAIMS = 160
MIN_WORDS, MAX_WORDS = 8, 70
_WS_RE = re.compile(r"\s+")
_SPLIT_RE = re.compile(r"(?<=[.!?])[\"”’)]?\s+(?=[A-Z(“\"])|\f|\n\s*\n")
_ABBREV_RE = re.compile(r"(?:\b(?:et al|e\.g|i\.e|cf|vs|approx|resp|Figs?|Eqs?|Refs?|Nos?|Sec|Tab|Dr|Prof|St|Inc|Ltd|Co)|\b[A-Z])\.$")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?\s?(?:%|percent\b|times\b|°C|K\b|kW|MW|V\b|mV|h\b|hours\b)", re.I)
_HEDGE_RE = re.compile(r"\b(may|might|could|possibl[ey]|perhaps|potentially|seems?|appears? to|is expected to|future (?:work|research))\b", re.I)
_OTHERS_RE = re.compile(r"\bet al\b|\[\d+(?:\s*[,–-]\s*\d+)*\]|\((?:[A-Z][\w’'-]+.{0,40}?,? (?:19|20)\d\d[a-z]?)\)")
MAX_CONTRASTS = 10
CONTRAST_SHARE = 0.15       # of the best claim's score
CONTRAST_RE = re.compile(
    r"\b(?:trade-?\s?offs?|at the (?:expense|cost) of|in contrast (?:to|with)|contrary to|unlike|disagree\w*|contradict\w*|"
    r"conflict(?:s|ing)? (?:with|between|objectives?)|inconsistent with|whereas|do(?:es)? not necessarily|not always|albeit)\b", re.I)
_SECTION_NO_RE = re.compile(r"(?<=[.!?])\s+\d{1,2}(?:\.\d{1,2})*\.?$")          # "... in all tests. 1." [Introduction]
_HEADER_RE = re.compile(r"\(\d{4}\)\s*\d{4,}|\b\d+ of \d+ [A-Z]|\b[A-Za-z]{24,}\b|\*\s|[\x00-\x08\x0e-\x1f•▪■]")   # a page header, words run together, a table note, a bulleted list
OFF_SUBJECT = 0.35          # the sentence, its passage and its paper's first page never name the question's subject
# A heading on its own line, run into the sentence below it: "Conclusion\nIn this paper", "4.2 Case study\nUsing"
_HEADING_RE = re.compile(r"(?:\d+(?:\.\d+)*\.?\s+)?[A-Z][^.!?\n]{2,60}\n(?=[A-Z][a-z]*\b)")
_REFERENCE_RE = re.compile(r"\b[A-Z][\w'’-]+,? (?:[A-Z]\.\s?)+(?:,| and\b|&).*\b(?:19|20)\d\d\b")   # "Kim, Y.B. and Noah, S.T., 1990, ..."
_GARBLED_RE = re.compile(r"[\uac00-\ud7a3\ue000-\uf8ff\ufffd]")     # math letters extracted as Hangul or private-use characters
_JOURNAL_RE = re.compile(r"\b(?:Int|Proc|Trans|Conf|Eng|Appl|Syst|Mech|Technol|Sci|Res|Rev|Lett|Mater|Chem|Phys)\.$")   # a reference cut at its journal: "..., Int."
_FIGURE_RE = re.compile(r"\b(?:Figs?\.|Figures?|Tables?|Eqs?\.|Section)\s*\(?\d", re.I)
_OUTLINE_RE = re.compile(r"\b(?:the (?:rest|remainder) of (?:this|the) (?:paper|article)|is organi[sz]ed as follows|section \d+ (?:presents|describes|discusses)|"
                         r"all rights reserved|creative commons|corresponding author|available online|open access article|"
                         r"declare that they have no|this work was supported|e-?mail address)\b|©", re.I)


@dataclass
class Claim:
    doc_id: str
    kind: str                   # book | article
    page: int | None
    start: int                  # into doc_text.text
    end: int
    text: str
    score: float
    finding: bool               # states a result
    kept: bool = False          # ticked by the owner in an earlier note

    @property
    def hash(self) -> str:
        return quote_hash(self.doc_id, self.text)


def clean(text: str) -> str:
    """How a span is shown: soft hyphens (a line-break mark) joined, whitespace collapsed."""
    return _WS_RE.sub(" ", re.sub("\xad\\s*", "", text)).strip()


def quote_hash(doc_id: str, text: str) -> str:
    words = "".join(re.findall(r"[^\W_]+", text.lower()))
    return hashlib.sha256(f"{doc_id}:{words}".encode()).hexdigest()[:16]


def verify(conn: sqlite3.Connection, claims: list[Claim]) -> list[Claim]:
    """The claims whose text is not the document's own at their offsets, or whose
    page is wrong: always empty, checked before a note is written."""
    bad, texts = [], {}
    for c in claims:
        if c.doc_id not in texts:
            row = conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (c.doc_id,)).fetchone()
            texts[c.doc_id] = row[0] if row else ""
        text = texts[c.doc_id]
        if clean(text[c.start:c.end]) != c.text or (c.page is not None and text.count("\f", 0, c.start) + 1 != c.page):
            bad.append(c)
    return bad


def sentences(text: str):
    """(start, end) of each sentence, with no surrounding whitespace. `et al.`,
    `Fig.` and initials don't end one."""
    start = 0
    cuts = [m for m in _SPLIT_RE.finditer(text)]
    for m in [*cuts, None]:
        end = m.start() if m else len(text)
        if m and "\f" not in m.group() and not re.search(r"\n\s*\n", m.group()) and _ABBREV_RE.search(text[max(start, end - 12):end]):
            continue
        piece = text[start:end]
        a = start + len(piece) - len(piece.lstrip())
        b = start + len(piece.rstrip())
        number = _SECTION_NO_RE.search(text[a:b])
        if number and number.start():
            b = a + number.start()
        heading = _HEADING_RE.match(text, a, b)
        if heading and len(heading.group().split()) <= 6 and not re.search(r"\b(?:the|a|an|of|and|in|for|by|to|with|[a-z]+ed)\s*$", heading.group()):
            a = heading.end()
        if b > a:
            yield a, b
        start = m.end() if m else len(text)


def is_prose(sentence: str) -> bool:
    words = sentence.split()
    if not MIN_WORDS <= len(words) <= MAX_WORDS or not sentence[0].isupper() or sentence[-1] not in ".!?":
        return False
    plain = sum(1 for w in words if re.fullmatch(r"[(\"“‘]?[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'’-]+[)\"”’,.;:!?]*", w))
    short = sum(1 for w in words if len(w) == 1)
    return plain / len(words) >= 0.65 and short / len(words) <= 0.15 and len(_REF_MARK_RE.findall(sentence)) < 2 \
        and not re.match(r"(?:Fig(?:ure|s)?|Table|Keywords?|Eq)\b", sentence) and not _OUTLINE_RE.search(sentence) and not _ABBREV_RE.search(sentence) \
        and not _HEADER_RE.search(sentence) and not _REFERENCE_RE.search(sentence) and not _GARBLED_RE.search(sentence) and not _JOURNAL_RE.search(sentence)


def _score(sentence: str, index: Index, weights: dict[int, float], subject: re.Pattern | None = None) -> tuple[float, bool]:
    dot = norm = 0.0
    for stem, n in tokenize(sentence).items():
        c = index.col.get(stem)
        if c is not None:
            w = (1 + math.log(n)) * float(index.idf[c])
            norm += w * w
            dot += w * weights.get(c, 0.0)
    if dot <= 0:
        return 0.0, False
    finding = bool(FINDING_RE.search(sentence))
    s = dot / math.sqrt(norm)
    s *= (1.5 if finding else 1.0) * (1.25 if CONTRIB_RE.search(sentence) else 1.0) * (1.2 if _NUMBER_RE.search(sentence) else 1.0)
    s *= (1.5 if subject and subject.search(sentence) else 1.0) * (0.6 if _FIGURE_RE.search(sentence) else 1.0)
    s *= (0.8 if _HEDGE_RE.search(sentence) else 1.0) * (0.7 if _OTHERS_RE.search(sentence) else 1.0)
    return s, finding


def candidates(conn: sqlite3.Connection, index: Index, evidence: Evidence, *, dropped: set[str] = frozenset()) -> list[list[Claim]]:
    """Per document of the evidence, every sentence that could be quoted, best
    first. `dropped` holds quote hashes the owner refused."""
    weights = {int(c): float(evidence.asked[c]) for c in np.flatnonzero(evidence.asked)}
    names = evidence.subject
    spans: dict[str, set[tuple[int, int]]] = {}
    for c in evidence.chunks:
        spans.setdefault(c.doc_id, set()).add((c.start, c.end))
    out: list[list[Claim]] = []
    for d in evidence.docs:
        row = conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (d.doc_id,)).fetchone()
        if row is None:
            continue
        text = row[0]
        first = conn.execute("SELECT char_start, char_end, page_start FROM chunks WHERE doc_id = ? ORDER BY seq LIMIT 1",
                             (d.doc_id,)).fetchone()
        chosen = spans.setdefault(d.doc_id, set())
        opening = False
        if first and d.kind == "article":
            chosen.add(first[:2])
            opening = bool(names and names.search(text[first[0]:first[1]]))
        paged = bool(first) and first[2] is not None
        found: dict[str, Claim] = {}
        for a, b in sorted(chosen):
            off = names is not None and not opening and not names.search(text[a:b])
            for s, e in sentences(text[a:b]):
                shown = clean(text[a + s:a + e])
                if not shown or not is_prose(shown):
                    continue
                score, finding = _score(shown, index, weights, names)
                score *= OFF_SUBJECT if off else 1.0
                claim = Claim(d.doc_id, d.kind, text.count("\f", 0, a + s) + 1 if paged else None, a + s, a + e, shown, score, finding)
                if score > 0 and claim.hash not in dropped:
                    found.setdefault(claim.hash, claim)         # an abstract printed twice is one claim
        out.append(sorted(found.values(), key=lambda c: (-c.score, c.start)))
    return out


def _best_first(claims: list[Claim]) -> list[Claim]:
    return sorted(claims, key=lambda c: (-c.score, c.doc_id, c.start))


def extract(found: list[list[Claim]], *, per_doc: int = PER_DOC, limit: int = MAX_CLAIMS) -> list[Claim]:
    """The best claims of `candidates`, at most `per_doc` from one document."""
    return _best_first([c for doc in found for c in doc[:per_doc]])[:limit]


def contrasts(found: list[list[Claim]], limit: int = MAX_CONTRASTS) -> list[Claim]:
    """The sentences in which authors themselves state a trade-off or a
    disagreement: each document's best one, of those close enough to the question."""
    best = [next((c for c in doc if CONTRAST_RE.search(c.text)), None) for doc in found]
    top = max((doc[0].score for doc in found if doc), default=0.0)
    return _best_first([c for c in best if c and c.score >= CONTRAST_SHARE * top])[:limit]
