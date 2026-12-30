"""`studyapp synth`: the stages in order, and what is stored.

`synthesize` only reads (it also runs on a read-only connection); `store`
writes the run's quotes with their offsets to synth_claims, after `verify`
has checked each against the document's text. The owner's ticks (synth_judgments,
idea_review) are read here and written by note.py's `save_ticks` alone.
"""
from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from studyapp.index.tagger import load_lexicon
from studyapp.synth import claims as stage3
from studyapp.synth.claims import Claim
from studyapp.synth.discover import Idea, ideas, passages_with_both
from studyapp.synth.evidence import Abstracts, Evidence, retrieve
from studyapp.synth.question import Question, content_words, decompose
from studyapp.synth.relations import Relation, relate
from studyapp.synth.themes import Theme, themes, vectors
from studyapp.text import normalize_phrase
from studyapp.use.passages import is_reference_text
from studyapp.use.query import Index

IDEAS = 8
IDEA_SEEDS = 3              # concepts of the question that ideas start from
THIN_DOCS = 3               # a part of the question with fewer documents behind its claims is a gap


class NotVerbatim(RuntimeError):
    pass


@dataclass
class Gap:
    what: str
    documents: int


@dataclass
class Synthesis:
    key: str
    question: Question
    also: str | None
    evidence: Evidence
    claims: list[Claim]
    themes: list[Theme]
    relations: list[Relation]
    contrasts: list[Claim]
    gaps: list[Gap]
    ideas: list[Idea]
    dropped: list[tuple[str, str, str]] = field(default_factory=list)       # (quote hash, doc_id, text)
    dropped_ideas: list[tuple[int, int]] = field(default_factory=list)
    model: bool = False         # the entailment model read the pairs


def question_key(text: str, about: str | None) -> str:
    return hashlib.sha256(f"{normalize_phrase(about or '')}|{normalize_phrase(text).rstrip('?. ')}".encode()).hexdigest()[:12]


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone() is not None


def _judged(conn: sqlite3.Connection, key: str) -> dict[str, tuple[str, str, str]]:
    if not _has(conn, "synth_judgments"):
        return {}
    return {h: (v, d, t) for h, v, d, t in conn.execute(
        "SELECT quote_hash, verdict, doc_id, text FROM synth_judgments WHERE question_key = ? ORDER BY quote_hash", (key,))}


def _keep(conn: sqlite3.Connection, key: str, found: list[Claim], judged: dict) -> list[Claim]:
    """The owner's kept quotes stay in, also when this run didn't choose them:
    they are looked up in the last run's claims and checked against the text."""
    kept = {h for h, (v, _, _) in judged.items() if v == "keep"}
    for c in found:
        c.kept = c.hash in kept
    missing = kept - {c.hash for c in found}
    if missing:
        for doc, page, a, b, text, kind in conn.execute(
                "SELECT s.doc_id, s.page, s.char_start, s.char_end, s.text, d.kind FROM synth_claims s JOIN documents d USING (doc_id) "
                "WHERE s.question_key = ?", (key,)).fetchall():
            c = Claim(doc, kind, page, a, b, text, 0.0, bool(stage3.FINDING_RE.search(text)), kept=True)
            if c.hash in missing and not stage3.verify(conn, [c]):
                found.append(c)
                missing.discard(c.hash)
    return found


def gaps(question: Question, claims: list[Claim], lexicon, names: dict[int, str]) -> list[Gap]:
    """The question's own words and concepts that few of the claims' documents speak
    of. A concept counts as spoken of when a claim has all its words, those of the
    concepts it names included ("degradation of the PEMFC": *PEM fuel cell degradation*)."""
    from studyapp.text import tokenize
    stems: dict[str, set[str]] = {}
    concepts: dict[int, set[str]] = {}
    labels = {cid: set(tokenize(label)) for cid, label in question.concepts}
    for c in claims:
        said, named = set(tokenize(c.text)), lexicon.count(c.text)
        for s in said:
            stems.setdefault(s, set()).add(c.doc_id)
        said = said.union(*(tokenize(names.get(cid, "")) for cid in named))
        for cid, label in labels.items():
            if cid in named or label and label <= said:
                concepts.setdefault(cid, set()).add(c.doc_id)
    out = [Gap(label, len(concepts.get(cid, ()))) for cid, label in question.concepts]
    inside = set(" ".join(label for _, label in question.concepts).split())
    for w in content_words(question.text):
        if normalize_phrase(w) not in inside:
            docs = set().union(*(stems.get(s, set()) for s in tokenize(w)), set())
            out.append(Gap(w, len(docs)))
    return sorted((g for g in out if g.documents < THIN_DOCS), key=lambda g: (g.documents, g.what))


def _half(conn: sqlite3.Connection, a: int, b: int, lexicon, taken: set[str]) -> Claim | None:
    """A sentence naming both concepts: the evidence for one half of an idea."""
    best: Claim | None = None
    for chunk in passages_with_both(conn, a, b, 60):
        row = conn.execute("SELECT c.doc_id, d.kind, c.char_start, c.char_end, c.page_start, t.text FROM chunks c "
                           "JOIN documents d USING (doc_id) JOIN doc_text t USING (doc_id) WHERE c.chunk_id = ?", (chunk,)).fetchone()
        if row is None:
            continue
        doc, kind, start, end, page, text = row
        if is_reference_text(text[start:end]):
            continue
        for s, e in stage3.sentences(text[start:end]):
            shown = stage3.clean(text[start + s:start + e])
            if not stage3.is_prose(shown) or not {a, b} <= lexicon.count(shown).keys():
                continue
            finding = bool(stage3.FINDING_RE.search(shown) or stage3.CONTRIB_RE.search(shown))
            c = Claim(doc, kind, text.count("\f", 0, start + s) + 1 if page is not None else None, start + s, start + e, shown,
                      1.0 + finding, finding)
            if c.hash not in taken and (best is None or c.score > best.score):
                best = c
        if best and best.finding:
            break
    return best


def with_quotes(conn: sqlite3.Connection, found: list[Idea], lexicon) -> list[Idea]:
    """Each idea's bridges that have a quotable sentence on both sides, best first, two at most."""
    for idea in found:
        for b, _ in idea.bridges:
            left = _half(conn, idea.a, b, lexicon, set())
            right = _half(conn, b, idea.c, lexicon, {left.hash}) if left else None
            if left and right:
                idea.quotes.append((b, left, right))
            if len(idea.quotes) == 2:
                break
    return found


def idea_seeds(question: Question, chosen: list[Theme], lexicon) -> list[int]:
    """The question's concepts, then the ones its shown quotes name most."""
    count = Counter(c for t in chosen for claim in t.shown for c in lexicon.count(claim.text))
    return list(dict.fromkeys([c for c, _ in question.concepts][:IDEA_SEEDS] + [c for c, _ in count.most_common(IDEA_SEEDS)]))[:IDEA_SEEDS]


def synthesize(conn: sqlite3.Connection, index: Index, text: str, *, about: str | None = None, also: str | None = None,
               nli=None, find_ideas: bool = True, pool: dict[str, int] | None = None, abstracts: Abstracts | None = None,
               progress=lambda what: None) -> Synthesis:
    lexicon = load_lexicon(conn)
    names = dict(conn.execute("SELECT concept_id, pref_label FROM concepts WHERE status = 'active'"))
    question = decompose(conn, text, about, also, lexicon=lexicon)
    key = question_key(text, about)
    judged = _judged(conn, key)
    progress("searching the library")
    evidence = retrieve(conn, index, question, abstracts=abstracts, **({"pool": pool} if pool else {}))
    progress(f"reading {len(evidence.docs)} documents")
    found = stage3.candidates(conn, index, evidence, dropped={h for h, (v, _, _) in judged.items() if v == "drop"})
    claims = _keep(conn, key, stage3.extract(found), judged)
    chosen = themes(claims, index, lexicon, names, asked=evidence.asked, question_concepts={c for c, _ in question.concepts})
    sims = [(lambda v: v @ v.T)(vectors(t.claims, index)) for t in chosen]
    progress("comparing claims" + (" with the entailment model" if nli else ""))
    out = Synthesis(key, question, also, evidence, claims, chosen, relate(chosen, sims, nli), stage3.contrasts(found),
                    gaps(question, claims, lexicon, names), [], [(h, d, t) for h, (v, d, t) in judged.items() if v == "drop"], model=nli is not None)
    if find_ideas:
        progress("looking for unexplored connections")
        out.ideas = with_quotes(conn, ideas(conn, idea_seeds(question, chosen, lexicon), top=IDEAS), lexicon)
        if _has(conn, "idea_review"):
            out.dropped_ideas = conn.execute("SELECT a, b FROM idea_review WHERE verdict = 'drop' ORDER BY a, b").fetchall()
    wrong = stage3.verify(conn, quoted(out))
    if wrong:
        raise NotVerbatim(f"{len(wrong)} quotes are not the documents' own text, e.g. {wrong[0].text[:80]!r}: nothing was written")
    return out


def quoted(s: Synthesis) -> list[Claim]:
    """Every claim a note of this synthesis can quote, each once."""
    every = [*s.claims, *s.contrasts, *(q for i in s.ideas for _, a, b in i.quotes for q in (a, b))]
    return list({c.hash: c for c in every}.values())


def store(conn: sqlite3.Connection, s: Synthesis) -> None:
    theme = {c.hash: t.label for t in s.themes for c in t.claims}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn:
        conn.execute("DELETE FROM synth_questions WHERE question_key = ?", (s.key,))        # and its claims, by cascade
        conn.execute("DELETE FROM synth_claims WHERE question_key = ?", (s.key,))
        conn.execute("INSERT INTO synth_questions VALUES (?, ?, ?, ?, ?)", (s.key, s.question.text, s.question.about, s.also, now))
        conn.executemany("INSERT INTO synth_claims VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         [(s.key, n, c.doc_id, c.page, c.start, c.end, c.hash, c.text, theme.get(c.hash))
                          for n, c in enumerate(quoted(s), 1)])
