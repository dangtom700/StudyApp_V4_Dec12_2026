"""Dossier: what has been done on a concept, as quotes to cite (`studyapp dossier`;
design: docs/superpowers/specs/2026-12-13-dossier-design.md).

For synthesis writing: the articles whose authors chose the concept as a
keyword (owner-rejected tags left out), newest first, each quoted from its
abstract (what the authors say they did, then what they found) with a
title-based citation: title, journal, year, DOI. Library articles have no
authors stored, and the owner chose local data only (2026-12-13).

Articles are grouped by setting: each goes under its most specific other
author keyword (the lowest keyword support), among those shared by at least
MIN_SETTING of the concept's articles, never the concept's own broader or
narrower concepts. Then the works these articles cite most (in the library
or not: a list for gathering), and the reading queue's book as background.
Reads the DB only; writes one vault note, notes/dossiers/<Concept>.md, whose
owner text below MARKER is kept.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from studyapp.corpus import crossref
from studyapp.use.display import display_title
from studyapp.use.export_obsidian import FOLDER, _allocate, _escape, _load_concepts, _load_docs, safe_name
from studyapp.use.export_reports import ReportResult, _put
from studyapp.use.queue import Source, best_book
from studyapp.vocab.define import WEAK_MINED

PER_SETTING = 15            # newest articles quoted per setting
SETTINGS = 8                # settings shown; the rest go under "Other settings"
MIN_SETTING = 3             # a keyword shared by at least this many of the concept's articles is a setting
CITED = 15                  # most-cited works listed
RELATED = 8                 # broader / narrower / related concepts shown, each
QUOTE_CHARS = 400
OTHER = "Other settings"
_LEAD_RE = re.compile(r"^(abstract|summary)\b[:.\s]*", re.I)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(])")
CONTRIB_RE = re.compile(r"\b(this (study|paper|work|article|research|review)|we (propose|present|develop|introduce|design|"
                        r"investigate)|(is|are) (proposed|developed|presented|introduced))\b", re.I)
FINDING_RE = re.compile(r"\b((results?|findings|experiments?|simulations?|tests?|analysis) (show|showed|indicated?|"
                        r"demonstrated?|revealed?|confirmed?|suggested?|verified?)|shows? that|showed that|"
                        r"demonstrat\w* that|outperform\w*|it (is|was) found|were found|we find|we found|found that|"
                        r"(is|are|was) shown)\b|\d+(\.\d+)? ?%", re.I)   # a finding in 66% of the abstracts (51% with the first three cues only)


@dataclass
class Quote:
    doc_id: str
    title: str
    journal: str | None
    year: int | None
    doi: str | None
    day: str                    # accepted, else received, else the year: for the order
    contribution: str | None
    finding: str | None


@dataclass
class Setting:
    concept_id: int | None      # None: other settings
    label: str
    count: int                  # articles under it
    quotes: list[Quote]         # the newest PER_SETTING


@dataclass
class Cited:
    doi: str
    label: str
    count: int                  # of the concept's articles citing it
    doc_id: str | None          # in the library


@dataclass
class Dossier:
    concept_id: int
    label: str
    definition: str | None
    source: str | None          # "Title, p. 12", a Wikipedia URL, or "your definition"
    broader: list[tuple[int, str]]
    narrower: list[tuple[int, str]]
    related: list[tuple[int, str]]
    articles: int
    settings: list[Setting] = field(default_factory=list)   # by articles, "Other settings" last
    cited: list[Cited] = field(default_factory=list)
    book: Source | None = None


def _sentence(text: str) -> str:
    return text if len(text) <= QUOTE_CHARS else text[:QUOTE_CHARS].rsplit(" ", 1)[0] + " …"


def contribution(abstract: str | None) -> tuple[str | None, str | None]:
    """(what the authors say they did, what they found) from an abstract: the
    first sentence with a contribution cue (else the first sentence) and the
    first sentence after it with a findings cue (else None)."""
    if not abstract or not abstract.strip():
        return None, None
    text = _LEAD_RE.sub("", " ".join(abstract.split()))
    sentences = [s for s in _SENTENCE_RE.split(text) if s]
    if not sentences:
        return None, None
    at = next((i for i, s in enumerate(sentences) if CONTRIB_RE.search(s)), 0)
    did = sentences[at]         # findings come after it: a share before it is background ("40% of energy use")
    found = next((s for s in sentences[at + 1:] if FINDING_RE.search(s)), None)
    return _sentence(did), _sentence(found) if found else None


def _definition(conn: sqlite3.Connection, concept_id: int) -> tuple[str | None, str | None]:
    rows = conn.execute(
        "SELECT d.text, d.source_kind, d.score, d.url, d.page_no, doc.title, doc.doc_id FROM concept_definitions d "
        "LEFT JOIN documents doc USING (doc_id) WHERE d.concept_id = ? "
        "ORDER BY d.source_kind = 'manual' DESC, d.score DESC", (concept_id,)).fetchall()
    for text, kind, score, url, page, title, doc in rows:
        if kind == "manual":
            return text, "your definition"
        if kind == "mined" and (score or 0) >= WEAK_MINED:
            return text, display_title(title, doc or "") + (f", p. {page}" if page is not None else "")
    for text, kind, score, url, page, title, doc in rows:
        if kind == "wikipedia":
            return text, url
    return None, None


def _relations(conn: sqlite3.Connection, concept_id: int) -> tuple[list, list, list]:
    active = dict(conn.execute("SELECT concept_id, pref_label FROM concepts WHERE status = 'active'"))
    pick = lambda rows: [(c, active[c]) for c in dict.fromkeys(c for (c,) in rows)    # noqa: E731
                         if c in active and c != concept_id][:RELATED]   # dict: related links are stored both ways
    broader = pick(conn.execute("SELECT dst FROM concept_relations WHERE src = ? AND rel = 'broader' "
                                "ORDER BY weight DESC, dst", (concept_id,)))
    narrower = pick(conn.execute("SELECT src FROM concept_relations WHERE dst = ? AND rel = 'broader' "
                                 "ORDER BY weight DESC, src", (concept_id,)))
    related = pick(conn.execute("SELECT CASE WHEN src = ? THEN dst ELSE src END FROM concept_relations "
                                "WHERE (src = ? OR dst = ?) AND rel = 'related' ORDER BY weight DESC",
                                (concept_id, concept_id, concept_id)))
    return broader, narrower, related


def dossier(conn: sqlite3.Connection, concept_id: int, *, per: int = PER_SETTING, settings: int = SETTINGS,
            cited: int = CITED) -> Dossier:
    label = conn.execute("SELECT pref_label FROM concepts WHERE concept_id = ?", (concept_id,)).fetchone()[0]
    definition, source = _definition(conn, concept_id)
    broader, narrower, related = _relations(conn, concept_id)
    rejected = {d for (d,) in conn.execute(
        "SELECT doc_id FROM tag_review WHERE concept_id = ? AND verdict = 'reject'", (concept_id,))}
    quotes: dict[str, Quote] = {}
    # DOIs: a paper held twice (173 in the library) is quoted and counted once; rejecting either copy rejects it
    seen = {doi.lower() for (doi,) in conn.execute(
        f"SELECT doi FROM documents WHERE doi IS NOT NULL AND doc_id IN ({','.join('?' * len(rejected))})",
        list(rejected))} if rejected else set()
    for doc_id, title, doi, journal, year, accepted, received, abstract in conn.execute(
            "SELECT DISTINCT d.doc_id, d.title, d.doi, m.journal, m.year, m.accepted, m.received, m.abstract "
            "FROM doc_keywords k JOIN documents d USING (doc_id) LEFT JOIN article_meta m USING (doc_id) "
            "WHERE k.concept_id = ? AND d.kind = 'article' ORDER BY m.abstract IS NULL, d.doc_id", (concept_id,)):
        if doc_id in rejected or (doi and doi.lower() in seen):
            continue
        if doi:
            seen.add(doi.lower())
        did, found = contribution(abstract)
        quotes[doc_id] = Quote(doc_id, display_title(title, doc_id), journal, year, doi,
                               accepted or received or (str(year) if year else ""), did, found)
    out = Dossier(concept_id, label, definition, source, broader, narrower, related, len(quotes))

    # settings: the articles' other author keywords
    support = dict(conn.execute("SELECT concept_id, support FROM concepts WHERE status = 'active'"))
    own = {concept_id} | {c for c, _ in broader} | {c for c, _ in narrower}
    keywords: dict[str, set[int]] = {d: set() for d in quotes}
    for doc_id, cid in conn.execute("SELECT doc_id, concept_id FROM doc_keywords WHERE concept_id IS NOT NULL"):
        if doc_id in keywords and cid in support and cid not in own:
            keywords[doc_id].add(cid)
    shared: dict[int, int] = {}
    for cids in keywords.values():
        for c in cids:
            shared[c] = shared.get(c, 0) + 1
    labels = dict(conn.execute("SELECT concept_id, pref_label FROM concepts"))
    chosen = sorted((c for c, n in shared.items() if n >= MIN_SETTING),
                    key=lambda c: (-shared[c], support.get(c) or 0, labels[c]))[:settings]
    groups: dict[int | None, list[Quote]] = {}
    for doc_id, q in quotes.items():
        mine = [c for c in chosen if c in keywords[doc_id]]
        home = min(mine, key=lambda c: (support.get(c) or 0, -shared[c], labels[c])) if mine else None
        groups.setdefault(home, []).append(q)
    newest = lambda qs: sorted(qs, key=lambda q: (q.day, q.doc_id), reverse=True)   # noqa: E731
    out.settings = sorted((Setting(c, labels[c], len(qs), newest(qs)[:per]) for c, qs in groups.items() if c is not None),
                          key=lambda s: (-s.count, s.label))
    rest = groups.get(None, [])
    out.settings.append(Setting(None, OTHER, len(rest), newest(rest)[:per]))

    # the works these articles cite most
    counts: dict[str, int] = {}
    refs: dict[str, str] = {}
    docs = list(quotes)
    for i in range(0, len(docs), 500):
        part = docs[i:i + 500]
        for doi, ref in conn.execute(f"SELECT cited_doi, ref_text FROM citations WHERE src_doc IN "
                                     f"({','.join('?' * len(part))})", part):
            counts[doi] = counts.get(doi, 0) + 1
            if ref and doi not in refs:
                refs[doi] = ref
    has_crossref = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'crossref_works'").fetchone()
    # retracted works: not recommended reading; a DOI that exists nowhere or names a whole journal: not a work
    gone = crossref.retracted_dois(conn) | crossref.unregistered_dois(conn) | crossref.serial_dois(conn) \
        | crossref.GHOST_DOIS
    for doi in sorted((d for d in counts if d not in gone), key=lambda d: (-counts[d], d))[:cited]:
        held = conn.execute("SELECT doc_id, title FROM documents WHERE lower(doi) = ?", (doi,)).fetchone()
        if held:
            out.cited.append(Cited(doi, display_title(held[1], held[0]), counts[doi], held[0]))
            continue
        title = conn.execute("SELECT title FROM crossref_works WHERE doi = ? AND found = 1",
                             (doi,)).fetchone() if has_crossref else None
        title = crossref.clean(title[0]) if title else None
        out.cited.append(Cited(doi, (title or refs.get(doi) or doi)[:200], counts[doi], None))
    out.book = best_book(conn, concept_id)
    return out


# --- the note ------------------------------------------------------------------------------

def _names(conn: sqlite3.Connection):
    concepts, docs = _load_concepts(conn), _load_docs(conn, ("book", "article"))
    _allocate(concepts, docs)
    return {c.concept_id: (c.label, c.name) for c in concepts}, {d.doc_id: d for d in docs}


def write_dossier(conn: sqlite3.Connection, d: Dossier, vault: Path) -> tuple[Path, str]:
    """(the note's path, "written" | "unchanged" | "skipped": a file of the
    owner's, without the marker, holds that name and is never overwritten)."""
    concepts, docs = _names(conn)

    def concept(cid: int, label: str) -> str:
        if cid not in concepts:
            return _escape(label)
        shown, name = concepts[cid]
        return f"[{_escape(shown)}](../concepts/{quote(name)}.md)"

    def doc(doc_id: str, label: str) -> str:
        if doc_id not in docs:
            return _escape(label)
        x = docs[doc_id]
        return f"[{_escape(x.title)}](../{FOLDER[x.kind]}/{quote(x.name)}.md)"

    shown = concepts.get(d.concept_id, (d.label[:1].upper() + d.label[1:], None))[0]
    lines = [f"# {shown}: what has been done", ""]
    if d.definition:
        src = f"[Wikipedia]({d.source})" if d.source and d.source.startswith("http") else f"*{_escape(d.source or '')}*"
        lines += [f"{_escape(d.definition)} — {src}", ""]
    related = [(name, items) for name, items in (("Broader", d.broader), ("Narrower", d.narrower), ("Related", d.related))
               if items]
    if related:
        lines += [" · ".join(f"{name}: " + ", ".join(concept(c, label) for c, label in items) for name, items in related), ""]
    lines += [f"Generated by `studyapp dossier`. **{d.articles:,} articles** have it as an author keyword. Each is quoted "
              f"from its abstract (what the authors say they did, then what they found), newest first, up to "
              f"{PER_SETTING} per setting; the setting is the article's most specific other keyword.", ""]
    for s in d.settings:
        if not s.count:
            continue
        head = OTHER if s.concept_id is None else concepts.get(s.concept_id, (s.label,))[0]
        lines += [f"## {_escape(head)} ({s.count:,} article{'s' if s.count != 1 else ''})", ""]
        for q in s.quotes:
            said = " ".join(f'"{_escape(x)}"' for x in (q.contribution, q.finding) if x) or "_no abstract_"
            cite = [_escape(q.title)] + [str(x) for x in (q.journal, q.year) if x]
            if q.doi:
                cite.append(f"[doi:{q.doi}](https://doi.org/{q.doi})")
            link = f" · [note](../{FOLDER['article']}/{quote(docs[q.doc_id].name)}.md)" if q.doc_id in docs else ""
            lines += [f"- {said}", f"  — {', '.join(cite)}{link}"]
        if s.count > len(s.quotes):
            lines.append(f"- … {s.count - len(s.quotes):,} older")
        lines.append("")
    if d.cited:
        lines += ["## Most cited by these articles", "",
                  "The works these articles cite most. Those not in the library are worth gathering.", ""]
        for c in d.cited:
            where = doc(c.doc_id, c.label) + " · in library" if c.doc_id else \
                f"{_escape(c.label)} · [doi:{c.doi}](https://doi.org/{c.doi}) · **not in library**"
            lines.append(f"- {where} · cited by {c.count:,}")
        lines.append("")
    if d.book:
        pages = f", pp. {d.book.pages[0]}–{d.book.pages[1]}" if d.book.pages else ""
        lines += ["## Background reading", "", f"- {doc(d.book.doc_id, d.book.title or '')}{pages}", ""]
    # a concept without a note: its id keeps the name its own ("u3si2 al" and "u3si2/al" are one safe name)
    name = concepts[d.concept_id][1] if d.concept_id in concepts else f"{safe_name(shown)} (concept {d.concept_id})"
    path = vault / "dossiers" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    result = ReportResult()
    _put(path, {"report": "dossier", "concept_id": d.concept_id, "concept": d.label}, "\n".join(lines), result)
    return path, "skipped" if result.skipped else "written" if result.written else "unchanged"
