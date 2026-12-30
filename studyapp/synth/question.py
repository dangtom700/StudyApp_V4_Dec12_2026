"""Stage 1: a question -> at most MAX_SUBQUERIES sub-queries and its concepts.

The question itself always stays the first sub-query: splitting helps recall on
questions with several parts and adds noise on precise ones. Parts come from
the wording ("A vs B", "effect of X on Y", "how does X influence Y", "both X
and Y"), then from narrower concepts of the ones it names. `about` is the
concept a question takes for granted ("which strategy buys the most life?",
about model predictive control): it is added to every sub-query. `also` holds
the owner's other words for what is asked ("fatigue, ageing"): one sub-query.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from studyapp.index.tagger import Lexicon, load_lexicon
from studyapp.text import normalize_phrase, stop_words

MAX_SUBQUERIES = 5
# Words that ask, not words that name the subject: no use to a search.
_ASKING = frozenset("""which whose whom whether does buy buys most best better worst good way ways use used using
    make makes get gets give gives work works influence influences affect affects impact impacts effect effects versus vs
    compare compared comparison difference differences role matter matters help helps enter enters there still much
    many really actually support supports library""".split())
# The kind of answer asked for: left out when other words remain ("which strategy buys the most life" is about life).
_KINDS = frozenset("strategy strategies approach approaches method methods technique techniques way ways".split())
_SPLITS = [
    re.compile(r"\b(?:effects?|impacts?|influence|role) of (?P<a>.+?) (?:on|in) (?P<b>.+)", re.I),
    re.compile(r"\bhow (?:do|does|can|could|did) (?P<a>.+?) (?:influence|affect|impact|change|improve|reduce|extend|enter)s? (?P<b>.+)",
               re.I),
    re.compile(r"\b(?:both|between) (?P<a>.+?) and (?P<b>.+)", re.I),
    re.compile(r"(?P<a>.+?)\s+(?:vs\.?|versus|compared (?:to|with)|rather than|or)\s+(?P<b>.+)", re.I),
]
_WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)


@dataclass
class SubQuery:
    text: str           # the words to search for
    why: str            # question | also | part | narrower
    subject: list[str] = field(default_factory=list)    # names of its concept, any of which must appear in a passage
    rest: list[str] = field(default_factory=list)       # the other words, any of which must


@dataclass
class Question:
    text: str
    about: str | None
    subqueries: list[SubQuery]
    concepts: list[tuple[int, str]] = field(default_factory=list)     # named in it, as (id, label)


def content_words(text: str) -> list[str]:
    """The words of `text` worth searching for, in order, each once."""
    stops = stop_words() | _ASKING
    out = [w for w in _WORD_RE.findall(text) if w.lower() not in stops and len(w) > 1]
    out = list(dict.fromkeys(out))
    return [w for w in out if w.lower() not in _KINDS] or out


def parts(text: str) -> list[str]:
    """The two sides of a question that joins or compares two things, else []."""
    text = text.strip().rstrip("?.! ")
    for pattern in _SPLITS:
        m = pattern.search(text)
        if m and content_words(m["a"]) and content_words(m["b"]):
            return [m["a"].strip(" ,"), m["b"].strip(" ,")]
    return []


def names(conn: sqlite3.Connection, concept_id: int, n: int = 4) -> list[str]:
    """The concept's commonest labels: the preferred one, spellings, acronyms."""
    return [label for (label,) in conn.execute(
        "SELECT label FROM concept_labels WHERE concept_id = ? AND length(label) > 2 "
        "ORDER BY kind = 'pref' DESC, freq DESC, label LIMIT ?", (concept_id, n))]


def decompose(conn: sqlite3.Connection, text: str, about: str | None = None, also: str | None = None,
              lexicon: Lexicon | None = None) -> Question:
    text = " ".join(text.split())
    lexicon = lexicon or load_lexicon(conn)
    labels = dict(conn.execute("SELECT concept_id, pref_label FROM concepts WHERE status = 'active'"))
    named = {c: None for c in lexicon.count(f"{about or ''}. {text}")}
    if about:
        from studyapp.vocab.build import find_concept
        cid = find_concept(conn, about)
        if cid in labels:
            named = {cid: None, **named}
    context = content_words(about or "")
    subject = next(iter(named), None)           # `about`, else the first concept the question names

    def sub(piece: str, why: str) -> SubQuery:
        words = content_words(piece)
        inside = set(normalize_phrase(labels[subject]).split()) if subject is not None else set()
        rest = [w for w in words if normalize_phrase(w) not in inside]
        return SubQuery(" ".join(dict.fromkeys(context + words)), why,
                        names(conn, subject) if subject is not None else ([about] if about else []), rest)

    out = [sub(text, "question")]
    if also:
        out.append(sub(also, "also"))
    out += [sub(p, "part") for p in parts(text)]
    for cid in named:
        for (label,) in conn.execute(
                "SELECT c.pref_label FROM concept_relations r JOIN concepts c ON c.concept_id = r.src "
                "WHERE r.dst = ? AND r.rel = 'broader' AND c.status = 'active' ORDER BY c.support DESC LIMIT 2", (cid,)):
            # the narrower label in place of the broader one, with the rest of the question
            rest = [w for w in content_words(text) if normalize_phrase(w) not in normalize_phrase(labels[cid]).split()]
            out.append(SubQuery(" ".join(dict.fromkeys(label.split() + rest)), "narrower", [label], rest))
    unique: dict[str, SubQuery] = {}
    for s in out:
        if s.text:
            unique.setdefault(" ".join(sorted(s.text.lower().split())), s)
    return Question(text, about, list(unique.values())[:MAX_SUBQUERIES], [(c, labels[c]) for c in named if c in labels])
