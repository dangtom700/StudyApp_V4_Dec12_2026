"""Stage 5: which claims may conflict, and which may say the same.

Only pairs worth reading are compared: same theme, different papers, enough
shared words (MIN_COS). A conflict is two findings, one saying a thing
rises and the other that it falls; the entailment model (nli.py), when installed, must read
a contradiction too, and it finds the pairs where each follows from the other.

What was tried on two real questions and read by hand (2026-12-29), and left
out: the model's contradictions alone (0 of its 18 surest were one: it takes
two different statements about one topic for a contradiction), a negation in
one of two like sentences (0 of 8), figures that don't overlap (0 of 8: two
studies always differ). So few pairs are reported, and all are leads for the
reader. Where authors state a disagreement themselves: claims.contrasts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from studyapp.synth.claims import Claim
from studyapp.synth.themes import Theme

MIN_COS = 0.25              # word overlap that makes a pair worth comparing
DIRECTION_COS = 0.35
MAX_PAIRS = 60              # pairs the model reads, most alike first (~0.2 s each)
MAX_AGREE = 6
CONFLICT = 0.9              # the model's probability to report one
AGREE = 0.95
_UP = r"increas\w*|improv\w*|ris(?:e[sn]?|ing)|rose|enhanc\w*|higher|extend\w*|accelerat\w*|gain\w*|longer|grow\w*|grew"
_DOWN = r"decreas\w*|reduc\w*|lower\w*|declin\w*|drop\w*|suppress\w*|shorten\w*|slow\w*|fell|fall\w*|diminish\w*|worse\w*|shorter"
_DIRECTION_RE = re.compile(rf"(?:(?P<up>{_UP})|(?P<down>{_DOWN}))", re.I)
_PASSIVE = {"is", "are", "was", "were", "be", "been", "significantly"}
_SKIP = _PASSIVE | {"the", "a", "an", "of", "by", "in", "and", "to", "its", "can", "has", "have", "with", "effectively", "that",
                    "this", "total", "overall", "average"}


@dataclass
class Relation:
    kind: str               # conflict | agree
    a: Claim
    b: Claim
    why: str                # shown in the note
    score: float            # the model's probability, or without it the words' overlap


def candidates(theme: Theme, sim: np.ndarray) -> list[tuple[float, int, int]]:
    out = []
    for i in range(len(theme.claims)):
        for j in range(i + 1, len(theme.claims)):
            if theme.claims[i].doc_id != theme.claims[j].doc_id and MIN_COS <= sim[i, j] < 0.95:
                out.append((float(sim[i, j]), i, j))
    return sorted(out, key=lambda x: (-x[0], x[1], x[2]))


def _directions(text: str) -> dict[str, str]:
    """The word a direction is about -> up | down: the ones before "is reduced", or after "reduces"."""
    out: dict[str, str] = {}
    words = re.findall(r"[A-Za-z-]+", text.lower())
    for i, w in enumerate(words):
        m = _DIRECTION_RE.fullmatch(w)
        if m:
            passive = i > 0 and words[i - 1] in _PASSIVE
            near = [x for x in (reversed(words[:i]) if passive else words[i + 1:]) if x not in _SKIP]
            for x in near[:2]:
                out.setdefault(x, "up" if m["up"] else "down")
    return out


def opposite(a: Claim, b: Claim) -> str | None:
    """The word one claim says rises and the other falls, if any."""
    x, y = _directions(a.text), _directions(b.text)
    return next((w for w in sorted(x.keys() & y.keys()) if x[w] != y[w]), None)


def relate(themes: list[Theme], sims: list[np.ndarray], nli=None, *, max_pairs: int = MAX_PAIRS) -> list[Relation]:
    """`sims[i]`: the word cosine between theme i's claims. Conflicts first."""
    pairs = []
    for t, sim in zip(themes, sims):
        pairs += [(cos, t.claims[i], t.claims[j]) for cos, i, j in candidates(t, sim)]
    pairs.sort(key=lambda p: (-p[0], p[1].hash, p[2].hash))
    conflicts = [Relation("conflict", a, b, f"opposite directions for \"{word}\"", cos)
                 for cos, a, b in pairs if cos >= DIRECTION_COS and a.finding and b.finding and (word := opposite(a, b))]
    if nli is None or not pairs:
        return conflicts
    conflicts = conflicts[:max_pairs]
    ruled = {(r.a.hash, r.b.hash) for r in conflicts}
    alike = [(a, b) for _, a, b in pairs if (a.hash, b.hash) not in ruled][:max(0, max_pairs - len(conflicts))]
    read = [(r.a, r.b) for r in conflicts] + alike
    both = nli([(a.text, b.text) for a, b in read] + [(b.text, a.text) for a, b in read])
    both = list(zip(both[:len(read)], both[len(read):]))
    out = []
    for r, (x, y) in zip(conflicts, both):
        r.score = max(x["contradiction"], y["contradiction"])
        if r.score >= CONFLICT:
            out.append(r)
    agree = []
    for (a, b), (x, y) in zip(alike, both[len(conflicts):]):
        p = min(x["entailment"], y["entailment"])
        if p >= AGREE:
            agree.append(Relation("agree", a, b, "each follows from the other", p))
    order = lambda r: (-r.score, r.a.hash, r.b.hash)       # noqa: E731
    once: list[Relation] = []
    used: set[str] = set()
    for r in sorted(agree, key=order):          # a sentence true of everything would pair with everything
        if used.isdisjoint((r.a.hash, r.b.hash)):
            once.append(r)
            used |= {r.a.hash, r.b.hash}
    return sorted(out, key=order) + once[:MAX_AGREE]
