"""Definitions mined from the library (docs/architecture.md L2 step 7).

Every page of every article and book is split into sentences; a sentence is
a candidate definition of a concept when it opens with one of the concept's
labels (or acronyms) and goes on like a definition, or names it at the end:

    copula      "Model predictive control (MPC) is an advanced control method that..."
                "Supercapacitors are electrochemical energy storage devices that..."
                "<label> refers to / is defined as / can be described as / denotes ..."
    appositive  "Digital twins, which are virtual replicas of physical assets, ..."
    naming      "A controller that optimizes over a receding horizon is called model
                 predictive control."

Skipped: sentences about the authors' own work ("we", "this paper"), figure
and table references, fragments that don't start with a capital, footnote
lines, and plural "X are W" where W is a participle or there's no class
clause ("are fitted using...", "are compact, inexpensive..."). Penalized:
evaluative openers ("X is a promising approach", "the most widely used": how
good X is, not what it is) and a definite article ("The membrane is a square
measuring 100 mm" is the paper's own membrane).

One pass over all sentences, with labels looked up by their first word, so
the cost doesn't grow with the vocabulary; documents are scanned in worker
processes (3.3 M pages).

Score = kind (copula 1.0, naming 0.8, appositive 0.7) x length (12-45 words:
1.0, else 0.6) x penalty (evaluative 0.5, "The" 0.6) x (0.2 + 0.5
cos(sentence, concept profile) + 0.3 agreement), where agreement counts
candidates from *other* documents saying much the same (cosine >=
AGREE_COS). A candidate far from the concept's profile (the label means
something else there; stricter for acronyms, FDI being both false data
injection and foreign direct investment) scores 0. The
top MAX_PER_CONCEPT distinct candidates are kept, with document and page.
"""
from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import scipy.sparse as sp

from studyapp.use.query import Index
from studyapp.vocab.normalize import label_key
from studyapp.vocab.profiles import Profiles, cosine, weights

MAX_PER_CONCEPT = 3
AGREE_COS = 0.25
DISTINCT_COS = 0.8          # two kept definitions must differ at least this much
MIN_PROFILE_COS = 0.03      # below: the label probably means something else there
MIN_ACRONYM_PROFILE_COS = 0.08   # acronyms are ambiguous across fields (FDI: false data injection / foreign direct investment)
MAX_LABEL_WORDS = 8
MIN_WORDS, MAX_WORDS = 8, 60
MAX_CANDIDATES = 200        # per concept, before scoring (the agreement step is quadratic)

_DETERMINER = {"the", "a", "an"}
_EVALUATIVE = frozenset("""
    promising important key crucial critical major significant popular challenging vital hot common
    essential attractive effective efficient powerful useful good great novel emerging growing
    fundamental central main primary serious major interesting valuable viable feasible prominent
    widely increasingly most best
""".split())
# After "are" with no article ("Supercapacitors are electrochemical devices"), not these:
_NOT_PLURAL_DEF = frozenset("""
    also used not still being often already widely increasingly more less very now currently
    becoming expected likely able usually generally typically commonly mainly mostly highly
    applied employed considered required needed shown presented given based found obtained
    investigated studied proposed discussed described listed summarized compared reported
    able unable present absent available responsible important essential crucial critical
    key necessary sensitive affected influenced limited subject prone difficult easy
    grown made built seen taken done run held kept set put driven written chosen drawn known shown
    given found thought brought caught split cut fed led spent sent
""".split())

_COPULA_RE = re.compile(
    r"^(?:\([^()]{1,25}\)\s*)?,?\s*(?:"
    r"(?P<det>(?:is|are)\s+(?:a|an|the|one)\s+(?P<w1>[\w-]+))"
    r"|(?:is|are)\s+(?:defined|known|referred)\b"
    r"|(?:is|are)\s+(?:commonly|typically|generally|usually|essentially|basically|often|broadly)\s+"
    r"(?:a|an|the|defined|known|referred|used\s+to\s+describe)\b"
    r"|(?P<plural>are\s+(?P<w2>[a-z][\w-]+))"
    r"|refers?\s+to\b|(?:can|may|could)\s+be\s+(?:defined|described|regarded|considered|viewed|"
    r"characterized|understood)\s+as\b|denotes?\b|describes?\s+(?:a|an|the)\b|"
    r"represents?\s+(?:a|an|the)\b|means\b)", re.I)
_APPOSITIVE_RE = re.compile(r"^(?:\([^()]{1,25}\)\s*)?,\s*(?:which\s+(?:is|are|refers)|a|an)\b", re.I)
_NAMING_RE = re.compile(r"\b(?:is|are)\s+(?:called|termed|named|known\s+as|referred\s+to\s+as)\s+"
                        r"(?:the\s+|a\s+|an\s+)?(?P<name>[^.,;:()]{3,80}?)\s*(?:\([^()]{1,20}\))?\s*\.$", re.I)
_CLASS_CLAUSE_RE = re.compile(r"\b(?:that|which|whose|where|in\s+which|used|consisting|composed|capable|"
                              r"designed\s+to|made\s+(?:of|from)|with)\b", re.I)
_SELF_RE = re.compile(r"\b(?:we|our|us|this\s+(?:paper|study|work|article|review|research|chapter|book))\b", re.I)
_FIGURE_RE = re.compile(r"\b(?:Fig|Figs|Figure|Table|Eq|Eqs|Equation|Section|Chapter|Ref|Refs|Reference|References)"
                        r"\.?\s*\(?\d", re.I)
# Equations: math italics, or what broken PDF fonts map them to (Hangul syllables: "푢(푡)").
# Not the operators block: "−5 °C", "≤ 0.2" are ordinary prose in this corpus.
_MATH_CHAR_RE = re.compile("[가-힣" + chr(0x1D400) + "-" + chr(0x1D7FF) + "]")
# Numeric [3,4-6] or author-year "(Xing et al., 2010b; Gao, 2015)" / "(2020)". No
# nested repetition: "(?:Author year;)+" backtracked exponentially on book pages
# with long citation lists (seconds per page, a stuck scan).
_CITATION_RE = re.compile(r" ?\[\d+(?: ?[,–-] ?\d+)*\]"
                          r"| ?\((?:[A-Z][^()]{0,400}?)?(?:19|20)\d{2}[a-z]{0,2}\)")
_FOOTNOTE_LINE_RE = re.compile(r"(?im)^[ \t]*(?:[*∗†‡].*|.*(?:corresponding author|e-mail address|"
                               r"https?://|www\.|©|copyright).*)$")
_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(])")
_ABBREV_END_RE = re.compile(r"\b(?:e\.g|i\.e|et al|Fig|Figs|Eq|Eqs|vs|approx|ca|cf|Ref|Refs|No|Dr|Mr|Prof)\.$")


@dataclass
class Candidate:
    concept_id: int
    text: str
    doc_id: str
    page_no: int
    kind: str                  # copula | naming | appositive
    words: int
    penalty: float             # evaluative opener 0.5, definite article 0.6
    acronym: bool              # matched by an acronym: needs a closer profile match
    vec: dict
    score: float = 0.0


def clean_page_text(text: str) -> str:
    text = _FOOTNOTE_LINE_RE.sub(" ", text)
    text = re.sub(r"\xad\s*", "", text)
    text = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "-", text)
    text = re.sub(r"\s+", " ", text)
    return _CITATION_RE.sub("", text)


def sentences(text: str) -> list[str]:
    out, buf = [], ""
    for part in _SPLIT_RE.split(text):
        buf = f"{buf} {part}" if buf else part
        if _ABBREV_END_RE.search(buf[-16:]):     # the tail only: a reference page joins hundreds of parts
            continue                          # "e.g. The", "et al. (2020)": not a boundary
        out.append(buf.strip())
        buf = ""
    if buf:
        out.append(buf.strip())
    return out


class LabelIndex:
    """label key -> concept id, looked up by a sentence's first word."""

    def __init__(self, labels: dict[str, int]):
        self.labels = labels
        self.first_words = {k.split()[0] for k in labels}

    def lookup_prefix(self, words: list[str]) -> tuple[int, int] | None:
        """(concept, words used) for the longest label `words` start with."""
        first = label_key(words[0]).split() if words else []
        if not first or first[0] not in self.first_words:
            return None
        for n in range(min(MAX_LABEL_WORDS, len(words)), 0, -1):
            cid = self.labels.get(label_key(" ".join(words[:n])))
            if cid is not None:
                return cid, n
        return None


def _is_acronym(words: list[str]) -> bool:
    letters = "".join(ch for w in words for ch in w if ch.isalpha())
    return len(words) == 1 and sum(ch.isupper() for ch in letters) >= 2


def _plural_definition(w: str, rest: str) -> bool:
    """`X are <w> ...` with no article: a class ("are electrochemical devices
    that store..."), not a passive ("are fitted"), an -ing form ("are
    time-varying") or a bare description ("are compact, inexpensive...")."""
    w = w.lower()
    if w in _NOT_PLURAL_DEF or w.endswith(("ly", "ed", "ing")):
        return False
    return bool(_CLASS_CLAUSE_RE.search(rest))


def candidate(sentence: str, labels: LabelIndex) -> tuple[int, str, float, bool] | None:
    """(concept, kind, penalty, by acronym) if `sentence` reads like a definition.
    penalty < 1 for an evaluative opener ("is a promising approach") or a
    definite article ("The membrane is a square..." is usually this paper's
    own object, not the general idea)."""
    if not sentence[:1].isupper() or not sentence.endswith("."):
        return None
    if _SELF_RE.search(sentence) or _FIGURE_RE.search(sentence):
        return None
    if sentence.count("=") >= 2 or len(_MATH_CHAR_RE.findall(sentence)) >= 3:
        return None                               # an equation, not a definition in words
    words = sentence.split()
    start = 1 if words[0].lower() in _DETERMINER else 0
    hit = labels.lookup_prefix(words[start:])
    if hit:
        cid, n = hit
        rest = " ".join(words[start + n:])
        if words[start + n - 1].endswith(","):
            rest = ", " + rest
        acronym = _is_acronym([w.strip(",") for w in words[start:start + n]])
        penalty = 0.6 if words[0].lower() == "the" else 1.0
        m = _COPULA_RE.match(rest)
        if m and (not m.group("plural") or _plural_definition(m.group("w2"), rest)):
            opening = {w.strip(",").lower() for w in rest.split()[:6]}
            if opening & _EVALUATIVE:
                penalty *= 0.5
            return cid, "copula", penalty, acronym
        if _APPOSITIVE_RE.match(rest):
            return cid, "appositive", penalty, acronym
    m = _NAMING_RE.search(sentence)
    if m:
        name = m.group("name").split()
        named = labels.lookup_prefix(name)
        if named and named[1] == len(name):
            return named[0], "naming", 1.0, _is_acronym(name)
    return None


def load_labels(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT l.label, l.concept_id FROM concept_labels l JOIN concepts c USING (concept_id) "
                        "WHERE c.status = 'active' ORDER BY l.freq").fetchall()
    return {label: cid for label, cid in rows}       # the most-used owner wins a shared label


# --- scanning (worker processes) ---------------------------------------------

_worker: dict = {}


def _init_worker(db_path: str, labels: dict[str, int]) -> None:
    _worker["conn"] = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    _worker["labels"] = LabelIndex(labels)


def _scan(doc_ids: list[str]) -> list[tuple]:
    conn, labels = _worker["conn"], _worker["labels"]
    out = []
    for doc_id in doc_ids:
        seen = set()
        for page_no, text in conn.execute("SELECT page_no, text FROM pages WHERE doc_id = ? ORDER BY page_no", (doc_id,)):
            if "." not in text:
                continue
            for s in sentences(clean_page_text(text)):
                n = s.count(" ") + 1
                if not MIN_WORDS <= n <= MAX_WORDS or s in seen:
                    continue
                hit = candidate(s, labels)
                if hit:
                    seen.add(s)
                    out.append((hit[0], s, doc_id, page_no, hit[1], n, hit[2], hit[3]))
    return out


def scan_library(db_path: Path, labels: dict[str, int], doc_ids: list[str], jobs: int = 4,
                 batch: int = 50, progress=None) -> list[tuple]:
    """(concept, sentence, doc, page, kind, words, penalty, acronym) for every
    candidate, in the order of `doc_ids` whatever the number of workers:
    scoring cuts tied candidates by order, so it must not depend on timing."""
    batches = [doc_ids[i:i + batch] for i in range(0, len(doc_ids), batch)]
    results: list[list[tuple] | None] = [None] * len(batches)
    done = 0
    if jobs <= 1:
        _init_worker(str(db_path), labels)
        try:
            for i, b in enumerate(batches):
                results[i] = _scan(b)
                done += len(b)
                if progress:
                    progress(done, len(doc_ids))
        finally:
            _worker.pop("conn").close()
    else:
        # Progress as batches finish (map would hide everything behind one slow
        # batch); results put back in submission order afterwards.
        pool = ProcessPoolExecutor(jobs, initializer=_init_worker, initargs=(str(db_path), labels))
        try:
            futures = {pool.submit(_scan, b): (i, len(b)) for i, b in enumerate(batches)}
            for f in as_completed(futures):
                i, n = futures[f]
                results[i] = f.result()
                done += n
                if progress:
                    progress(done, len(doc_ids))
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)    # don't run the queued batches first
            raise
        pool.shutdown()
    return [row for found in results for row in found]


# --- scoring -----------------------------------------------------------------

def score_candidates(rows: list[tuple], index: Index, profiles: Profiles) -> dict[int, list[Candidate]]:
    by_concept: dict[int, list[tuple]] = defaultdict(list)
    for row in rows:
        by_concept[row[0]].append(row)
    out: dict[int, list[Candidate]] = {}
    for cid, items in by_concept.items():
        # Very common concepts: keep the best-shaped candidates for scoring.
        items.sort(key=lambda r: (r[4] != "copula", -r[6], not 12 <= r[5] <= 45))
        cands = [Candidate(*r[:8], vec=weights(index, r[1], None)) for r in items[:MAX_CANDIDATES]]
        _score(cands, profiles.as_dict(cid))
        out[cid] = cands
    return out


def _similarities(cands: list[Candidate]) -> np.ndarray:
    """Pairwise cosine of the candidates (unit vectors): one sparse product."""
    cols = {c: i for i, c in enumerate({k for cand in cands for k in cand.vec})}
    data, ri, ci = [], [], []
    for r, cand in enumerate(cands):
        for k, v in cand.vec.items():
            ri.append(r)
            ci.append(cols[k])
            data.append(v)
    m = sp.csr_matrix((data, (ri, ci)), shape=(len(cands), max(len(cols), 1)))
    return (m @ m.T).toarray()


def _score(cands: list[Candidate], profile: dict) -> None:
    sims = _similarities(cands) if cands else np.zeros((0, 0))
    docs = [c.doc_id for c in cands]
    for i, c in enumerate(cands):
        prof = cosine(c.vec, profile) if profile else 0.0
        if profile and prof < (MIN_ACRONYM_PROFILE_COS if c.acronym else MIN_PROFILE_COS):
            c.score = 0.0
            continue
        others = len({docs[j] for j in np.flatnonzero(sims[i] >= AGREE_COS) if docs[j] != c.doc_id})
        agree = min(1.0, math.log1p(others) / math.log(6))
        kind = {"copula": 1.0, "naming": 0.8}.get(c.kind, 0.7)
        length = 1.0 if 12 <= c.words <= 45 else 0.6
        c.score = round(kind * length * c.penalty * (0.2 + 0.5 * prof + 0.3 * agree), 4)


def best(cands: list[Candidate], k: int = MAX_PER_CONCEPT) -> list[Candidate]:
    kept: list[Candidate] = []
    for c in sorted(cands, key=lambda c: -c.score):
        if c.score <= 0:
            break
        if all(cosine(c.vec, o.vec) < DISTINCT_COS for o in kept):
            kept.append(c)
            if len(kept) == k:
                break
    return kept
