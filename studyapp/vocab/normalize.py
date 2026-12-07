"""Keyword normalization (docs/architecture.md L2 step 2).

    "Proton-Exchange Membrane Fuel Cells (PEMFCs)"
        -> label "proton exchange membrane fuel cell", acronym "pemfc"

- NFKC, lowercase; hyphens, dashes and slashes-between-words count as spaces.
- A trailing parenthetical that looks like an acronym is split off as an
  alias; one that doesn't ("(nonlinear)") is kept as words.
- The head noun (the last word) is singularized: "fuel cells" -> "fuel cell",
  "batteries" -> "battery"; "-ics" words, "-ss", "-us", "-is" and a short
  exception list stay as they are ("dynamics", "process", "analysis", "gas").
- The match key is the normalized label itself: two keywords are the same
  concept candidate when their keys are equal.
"""
from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple

MIN_LABEL_CHARS = 3        # "no labels of <= 2 chars" (M1 acceptance)

_DASHES_RE = re.compile(r"[‐-―−_-]+")
_PAREN_TAIL_RE = re.compile(r"^(.*?)\s*[(\[]\s*([^()\[\]]{1,15})\s*[)\]]\s*$")
_LEAD_ACRONYM_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]{1,9}s?)\s*[(\[]\s*([^()\[\]]{6,})\s*[)\]]\s*$")
_NON_WORD_RE = re.compile(r"[^\w\s+&/.']")
_WS_RE = re.compile(r"\s+")
_ACRONYM_RE = re.compile(r"^[a-z][a-z0-9]{1,9}$")

_KEEP_PLURAL = frozenset("""
    gas bias lens series species means news physics data media criteria phenomena
    always perhaps thus
    chaos cosmos ethos pathos logos kudos atlas canvas alias
""".split())


def singularize(word: str) -> str:
    w = word
    if len(w) <= 3 or w in _KEEP_PLURAL or not w.isalpha():
        return w
    if w.endswith(("ics", "ss", "us", "is", "ous")):
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("sses", "shes", "ches", "xes", "zes")):
        return w[:-2]
    if w.endswith("ses") and w[-4] in "aeiou" and not w.endswith(("uses", "oses")):
        return w[:-1]                     # "phases" -> "phase", "cases" -> "case"
    if w.endswith("s") and not w.endswith("'s"):
        return w[:-1]
    return w


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().replace("’", "'")
    text = _DASHES_RE.sub(" ", text)
    text = re.sub(r"(?<=[a-z])/(?=[a-z])", " ", text)       # "heat/mass transfer"
    text = _NON_WORD_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip(" .'/&")


def acronym_key(short: str, strict: bool = False) -> str | None:
    """'PEMFCs' -> 'pemfc', 'Sofcs' -> 'sofc'; None if it doesn't look like an acronym.

    strict (running text): at least two capitals, so "(Hydrogen)" is not one.
    Otherwise (an author's keyword, often lower-cased: "(mpc)") a short word
    of up to 6 letters in any case also counts."""
    s = re.sub(r"[\s.\-]", "", unicodedata.normalize("NFKC", short).strip())
    n_upper = sum(ch.isupper() for ch in s)
    if n_upper < 2 and (strict or len(s) > 6):
        return None
    if len(s) > 2 and s.endswith("s") and (s[:-1].isupper() or (n_upper < 2 and len(s) >= 5)):
        s = s[:-1]                                        # plural: "PEMFCs", "Sofcs"
    s = s.lower()
    return s if _ACRONYM_RE.match(s) else None


def label_key(text: str) -> str:
    """The match key: cleaned words with a singular head."""
    words = _clean(text).split()
    if not words:
        return ""
    words[-1] = singularize(words[-1])
    return " ".join(words)


class Normalized(NamedTuple):
    key: str                 # match key ("" when nothing usable remains)
    acronym: str | None      # alias split off the label, as an acronym key


def normalize_keyword(raw: str) -> Normalized:
    text = unicodedata.normalize("NFKC", raw).strip().rstrip(".;,")
    acronym = None
    m = _PAREN_TAIL_RE.match(text)
    if m and m.group(1):
        inner = acronym_key(m.group(2))
        if inner:
            text, acronym = m.group(1), inner
    else:
        m = _LEAD_ACRONYM_RE.match(text)                  # "PEMFC (proton exchange ...)"
        if m and acronym_key(m.group(1)):
            text, acronym = m.group(2), acronym_key(m.group(1))
    key = label_key(text)
    if len(key) < MIN_LABEL_CHARS:
        key = ""
    if acronym and len(acronym) < MIN_LABEL_CHARS:
        acronym = None
    return Normalized(key, acronym)


def is_acronym_key(key: str) -> bool:
    return " " not in key and bool(_ACRONYM_RE.match(key))
