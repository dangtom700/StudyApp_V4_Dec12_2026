"""Merge keyword spellings into concepts (docs/architecture.md L2 step 4).

Union-find over normalized keyword keys. Two keys join when:

1. they normalize to the same key ("PEM fuel cells" = "pem fuel cell");
2. an author wrote one as the other's acronym ("model predictive control (MPC)"),
   or a keyword is an acronym whose dominant expansion in the article text is
   the other ("PEMFC" -> "proton exchange membrane fuel cell");
3. expanding an upper-case acronym token gives the other
   ("PEM fuel cell" -> "proton exchange membrane fuel cell");
4. they are two expansions of one acronym with the same initials and the same
   head word: "proton exchange membrane fuel cell" = "polymer electrolyte
   membrane fuel cell" (both PEMFC), but not "state of charge" and "solid
   oxide cell" (both SOC, different heads).

An acronym joins only its *dominant* expansion, so an ambiguous one cannot
bridge two concepts. Spellings of one expansion pool their votes first
(_variant: every word singular, no function words): FMEA is defined as
"failure mode and effects analysis" 10 times, "...effect analysis" 8 and
"failure modes and effects analysis" 6 (and once "...mode effect analysis"):
one expansion with 25 of 26 votes, not three rivals with at most 38%. Counted
apart they left FMEA with no dominant expansion, and on 2026-12-06 the concept
fell apart into three one-article candidates (it had been active). The
spellings then join it.

"fuel cell" stays its own concept: it is the broader
term (hierarchy.py), not a spelling.

The pref label is the most-used spelling that is not an acronym; a concept
is active when its spellings together appear in >= MIN_SUPPORT articles.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from studyapp.text import _stem
from studyapp.vocab.acronyms import AcronymTable
from studyapp.vocab.normalize import MIN_LABEL_CHARS, label_key, normalize_keyword, singularize

MIN_SUPPORT = 3            # articles, after merging (docs/architecture.md)
MERGE_MIN_DOCS = 3         # a second expansion of an acronym must be this common...
MERGE_MIN_SHARE = 0.05     # ...and this share of the acronym's uses
_FUNCTION_WORDS = frozenset("a an and by for in of on the to with".split())


class UnionFind:
    def __init__(self):
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


@dataclass
class Concept:
    pref: str
    labels: dict[str, int]                 # key -> articles using that spelling (0: expansion only)
    acronyms: set[str]
    docs: set[str]

    @property
    def support(self) -> int:
        return len(self.docs)


@dataclass
class Vocabulary:
    concepts: list[Concept]
    key_of_raw: dict[str, str]             # raw keyword -> its key (or acronym key)
    concept_of_key: dict[str, int] = field(default_factory=dict)   # key -> index into concepts

    def active(self) -> list[Concept]:
        return [c for c in self.concepts if c.support >= MIN_SUPPORT]


def _initials(key: str) -> str:
    return "".join(w[0] for w in key.split())


def _head(key: str) -> str:
    return _stem(key.split()[-1])


def _variant(key: str) -> str:
    """What spellings of one expansion share: every word singular, no function
    words ("failure modes and effects analysis" = "failure mode effect analysis")."""
    return " ".join(singularize(w) for w in key.split() if w not in _FUNCTION_WORDS) or key


def build_vocabulary(keywords: list[tuple[str, str]], acronyms: AcronymTable) -> Vocabulary:
    """keywords: (doc_id, raw keyword) pairs."""
    uf = UnionFind()
    docs: dict[str, set[str]] = defaultdict(set)
    upper_tokens: dict[str, set[str]] = defaultdict(set)   # key -> tokens written in capitals
    asserted: dict[str, Counter] = defaultdict(Counter)    # acronym -> {long key: keywords asserting it}
    key_of_raw: dict[str, str] = {}

    for doc_id, raw in keywords:
        n = normalize_keyword(raw)
        if n.key:
            key_of_raw[raw] = n.key
            docs[n.key].add(doc_id)
            uf.find(n.key)
            words = label_key(raw.split("(")[0]).split()
            caps = [w for w in raw.split("(")[0].replace("-", " ").split() if sum(ch.isupper() for ch in w) >= 2]
            upper_tokens[n.key].update(label_key(w) for w in caps if label_key(w) in words)
        if n.acronym:
            if n.key:
                asserted[n.acronym][n.key] += 1
            else:
                key_of_raw.setdefault(raw, n.acronym)

    def votes_of(short: str) -> Counter:
        """Text definitions plus keyword assertions, per spelling of the expansion."""
        votes = Counter(acronyms.counts.get(short, {}))
        votes.update(asserted.get(short, {}))
        return votes

    def spellings(short: str, long_key: str) -> list[str]:
        variant = _variant(long_key)
        return [k for k in votes_of(short) if _variant(k) == variant]

    def dominant(short: str) -> str | None:
        """The expansion `short` stands for, as its commonest spelling. Spellings
        pool their votes: they are one expansion, not rivals."""
        votes = votes_of(short)
        if not votes:
            return None
        pooled: Counter = Counter()
        for k, n in votes.items():
            pooled[_variant(k)] += n
        variant, n = pooled.most_common(1)[0]
        if n < 2 or n < 0.5 * sum(votes.values()):
            return None
        return max((k for k in votes if _variant(k) == variant), key=lambda k: votes[k])

    keys = list(docs)
    # 2. Single-word keys that are acronyms join their expansion; asserted acronyms
    #    too, and acronyms the text defines for a keyword (>= MERGE_MIN_DOCS articles),
    #    so "MPC" labels model predictive control even where no author used it.
    text_shorts = set()
    for s, c in acronyms.counts.items():
        main = dominant(s) if c else None
        if main:
            sp = spellings(s, main)
            if any(k in docs for k in sp) and sum(c.get(k, 0) for k in sp) >= MERGE_MIN_DOCS:
                text_shorts.add(s)
    shorts = {k for k in keys if " " not in k} | set(asserted) | text_shorts
    for short in shorts:
        long_key = dominant(short)
        if long_key and long_key != short:
            uf.union(short, long_key)
            if short not in docs:
                docs.setdefault(short, set())
            # The other spellings of that expansion join it; a common one (as
            # rule 4 asks of a second expansion) is also kept as a label.
            votes = votes_of(short)
            for other in spellings(short, long_key):
                if other != long_key and other != short:
                    uf.union(other, long_key)
                    if votes[other] >= MERGE_MIN_DOCS:
                        docs.setdefault(other, set())
    # 3. Upper-case acronym tokens expanded inside multi-word keys.
    for key in keys:
        words = key.split()
        if len(words) < 2:
            continue
        expanded = [dominant(w) if w in upper_tokens[key] and dominant(w) else w for w in words]
        new_key = label_key(" ".join(expanded))
        if new_key != key:
            uf.union(key, new_key)
            docs.setdefault(new_key, set())
    # 4. Several expansions of one acronym: same initials, same head.
    for short in set(acronyms.counts) | set(asserted):
        votes = Counter(acronyms.counts.get(short, {}))
        votes.update(asserted.get(short, {}))
        main = dominant(short)
        if not main:
            continue
        total = sum(votes.values())
        for other, n in votes.items():
            if (other != main and n >= MERGE_MIN_DOCS and n >= MERGE_MIN_SHARE * total
                    and _initials(other) == _initials(main) and _head(other) == _head(main)
                    and (other in docs or main in docs)):
                uf.union(other, main)
                docs.setdefault(other, set())
                docs.setdefault(main, set())

    groups: dict[str, list[str]] = defaultdict(list)
    for key in docs:
        groups[uf.find(key)].append(key)

    concepts: list[Concept] = []
    for members in groups.values():
        all_docs = set().union(*(docs[k] for k in members))
        if not all_docs:
            continue                      # an expansion nobody used as a keyword
        acronym_members = {k for k in members if " " not in k and dominant(k) in members}
        words = [k for k in members if k not in acronym_members] or members
        pref = max(words, key=lambda k: (len(docs[k]), -len(k), k))
        # "SOFCS" beside "sofc" is a plural, not a second acronym ("MEMS" alone stays).
        acronym_members -= {k for k in acronym_members if k.endswith("s") and k[:-1] in acronym_members}
        labels = {k: len(docs[k]) for k in members if len(k) >= MIN_LABEL_CHARS
                  and not (k.endswith("s") and " " not in k and k[:-1] in acronym_members)}
        concepts.append(Concept(pref, labels, acronym_members & set(labels), all_docs))
    concepts.sort(key=lambda c: (-c.support, c.pref))
    concept_of_key = {k: i for i, c in enumerate(concepts) for k in c.labels}
    return Vocabulary(concepts, key_of_raw, concept_of_key)
