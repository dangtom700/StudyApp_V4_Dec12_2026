"""M2, in two stages.

`studyapp profiles` (~3 min on the library):
1. Profiles of the active article concepts (vocab/profiles.py).
2. V2's Wikipedia topics (table wiki_topics): merged into an article concept
   by label or profile, or kept as source='wikipedia' concepts with their own
   profiles (wikipedia.py). All profiles are saved next to the index
   (concept_profiles.npz). Fingerprint 'profiles': vocabulary, index, topics.
   This is all `tag` needs.

`studyapp define` (~25 min on the library; runs `profiles` first if stale):
3. Definitions mined from every page of every document (definitions.py).
4. For active article concepts still without a definition: the Wikipedia
   lead paragraph, when relevant (wikipedia.py; skipped with wiki=False).
5. One primary definition per concept: manual, else the best mined one, else
   Wikipedia.
Mined and Wikipedia definitions are replaced on every run; 'manual' ones are
the owner's and are never touched. Fingerprint 'definitions': the profiles
fingerprint, online/offline and DEFINITIONS_VERSION.

Splitting them lets `tag` run straight after `add` + `vocab`: before, it had
to wait for the full definition scan, which only concept pages need.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import scipy.sparse as sp

from studyapp import db
from studyapp.use.query import Index, load_index
from studyapp.vocab.definitions import best, load_labels, scan_library, score_candidates
from studyapp.vocab.normalize import label_key
from studyapp.vocab.profiles import Profiles, add_rows, build_profiles, save_profiles
from studyapp.vocab.wikipedia import Client, Topic, lead_definitions, load_topics, match_topics, topics_digest

STAGE = "definitions"
PROFILES_STAGE = "profiles"
DEFINITIONS_VERSION = 4     # 4: keyed on the profiles stage
PROFILES_VERSION = 1
WEAK_MINED = 0.2            # best mined score below this: a relevant Wikipedia lead becomes primary instead


@dataclass
class ProfilesResult:
    skipped: bool = False
    concepts: int = 0                   # article concepts with a profile
    topics: int = 0
    topics_by_label: int = 0
    topics_by_profile: int = 0
    wiki_concepts: int = 0


@dataclass
class DefineResult:
    skipped: bool = False
    profiles: ProfilesResult | None = None   # the profiles stage, run first
    active: int = 0                     # active article concepts
    mined_concepts: int = 0             # ... with a mined definition
    mined: int = 0                      # mined definitions kept (<= 3 per concept)
    candidates: int = 0
    lead_concepts: int = 0              # article concepts defined by a Wikipedia lead (API or topic)
    defined: int = 0                    # active article concepts with any definition
    requests: int = 0
    primary: Counter = field(default_factory=Counter)


class NoTopics(RuntimeError):
    """No Wikipedia topics to build from, yet Wikipedia concepts exist: going on
    would delete them all, with their tags."""


def _profiles_fingerprint(conn: sqlite3.Connection) -> str:
    return (f"p{PROFILES_VERSION}/{db.get_fingerprint(conn, 'vocab')}/{db.get_fingerprint(conn, 'vectors')}"
            f"/topics:{topics_digest(conn)}")


def _fingerprint(conn: sqlite3.Connection, wiki: bool) -> str:
    return f"v{DEFINITIONS_VERSION}/{db.get_fingerprint(conn, PROFILES_STAGE)}/{'wiki' if wiki else 'offline'}"


def profiles_current(conn: sqlite3.Connection) -> bool:
    """Were the saved profiles built from the current vocabulary, index and topics?"""
    return db.get_fingerprint(conn, PROFILES_STAGE) == _profiles_fingerprint(conn)


def _check_topics(conn: sqlite3.Connection) -> None:
    if not conn.execute("SELECT 1 FROM wiki_topics LIMIT 1").fetchone():
        n = conn.execute("SELECT count(*) FROM concepts WHERE source = 'wikipedia'").fetchone()[0]
        if n:
            raise NoTopics(f"no Wikipedia topics in the database, but {n:,} Wikipedia concepts: rebuilding would "
                           f"delete them and their tags.")


@dataclass
class _ArticleSide:
    index: Index
    profiles: Profiles                  # article concepts only
    active: dict[int, str]              # active article concept -> pref label
    topics: list[Topic]                 # matched against the article concepts


def _article_side(conn: sqlite3.Connection, index_dir: Path) -> _ArticleSide:
    """Deterministic from the vocabulary, the index and the topics, so `define`
    recomputes it rather than storing the topic matches (~3 min on the library:
    the profiles and the topic weights). Reads no Wikipedia concept, so the
    profiles stage writing those doesn't make it stale."""
    index = load_index(index_dir)
    profiles = build_profiles(conn, index)
    active = dict(conn.execute("SELECT concept_id, pref_label FROM concepts "
                               "WHERE status = 'active' AND source = 'article'"))
    topics = load_topics(conn, index)
    match_topics(topics, profiles, {k: c for k, c in load_labels(conn).items() if c in active})
    return _ArticleSide(index, profiles, active, topics)


def _row(vec: dict, n: int) -> sp.csr_matrix:
    cols = np.fromiter(vec.keys(), dtype=np.int64, count=len(vec))
    vals = np.fromiter(vec.values(), dtype=np.float64, count=len(vec))
    return sp.csr_matrix((vals, (np.zeros(len(vec), dtype=np.int64), cols)), shape=(1, n))


def build_concept_profiles(conn: sqlite3.Connection, index_dir: Path, *, force: bool = False,
                           log=print) -> ProfilesResult:
    """Stage `profiles`: article and Wikipedia concept profiles, and the
    Wikipedia concepts themselves (their ids follow their title; a rejected one
    stays rejected; ids are never reused)."""
    return _update_profiles(conn, index_dir, force=force, log=log)[0]


def _update_profiles(conn: sqlite3.Connection, index_dir: Path, *, force: bool,
                     log) -> tuple[ProfilesResult, _ArticleSide | None]:
    """build_concept_profiles, also returning the article side it built (None
    when skipped), so that `define` need not build it a second time."""
    _check_topics(conn)
    fingerprint = _profiles_fingerprint(conn)
    if not force and db.get_fingerprint(conn, PROFILES_STAGE) == fingerprint:
        return ProfilesResult(skipped=True), None
    side = _article_side(conn, index_dir)
    index = side.index
    leftovers = [t for t in side.topics if t.merged_into is None]
    log(f"profiles: {len(side.profiles.concept_ids)} article concepts")

    with conn:
        old = {pref: (cid, status) for cid, pref, status in
               conn.execute("SELECT concept_id, pref_label, status FROM concepts WHERE source = 'wikipedia'")}
        keep_titles = {t.title for t in leftovers}
        conn.executemany("DELETE FROM concepts WHERE concept_id = ?",
                         [(cid,) for pref, (cid, _) in old.items() if pref not in keep_titles])
        fresh = iter(db.new_concept_ids(conn, sum(t.title not in old for t in leftovers)))   # never reused
        wiki_ids: dict[str, int] = {}
        for t in leftovers:
            cid, status = old.get(t.title, (None, "active"))
            if cid is None:
                cid = next(fresh)
            wiki_ids[t.title] = cid
            conn.execute("INSERT INTO concepts(concept_id, pref_label, source, support, status) "
                         "VALUES (?, ?, 'wikipedia', 0, ?) ON CONFLICT(concept_id) DO UPDATE SET "
                         "pref_label = excluded.pref_label", (cid, t.title, status))
            conn.execute("DELETE FROM concept_labels WHERE concept_id = ?", (cid,))
            conn.execute("INSERT INTO concept_labels(concept_id, label, kind, freq) VALUES (?, ?, 'pref', 0)",
                         (cid, label_key(t.title) or t.title))

    # Saved before the fingerprint is recorded: an interrupted run must not be
    # remembered as done with stale profiles on disk (the tagger reads them).
    n = len(index.stems)
    save_profiles(add_rows(side.profiles, {wiki_ids[t.title]: _row(t.vec, n) for t in leftovers if t.vec}), index_dir)
    with conn:
        db.set_fingerprint(conn, PROFILES_STAGE, fingerprint)
    return ProfilesResult(False, len(side.profiles.concept_ids), len(side.topics),
                          sum(t.how == "label" for t in side.topics), sum(t.how == "profile" for t in side.topics),
                          len(leftovers)), side


def _spellings(conn: sqlite3.Connection) -> dict[int, str]:
    """Each concept's commonest author spelling, without a bracketed acronym:
    a better Wikipedia title than the normalized label, which has lost its
    hyphens and capitals ("Condition-based maintenance", not "condition based
    maintenance")."""
    out: dict[int, str] = {}
    for cid, raw, _ in conn.execute(
            "SELECT concept_id, raw_keyword, count(*) AS n FROM doc_keywords WHERE concept_id IS NOT NULL "
            "GROUP BY concept_id, raw_keyword ORDER BY concept_id, n DESC, raw_keyword"):
        if cid not in out:
            text = re.sub(r"\s*\([^()]*\)", "", raw).strip(" .;,")
            if len(text) >= 3:
                out[cid] = text[0].upper() + text[1:]
    return out


def build_definitions(conn: sqlite3.Connection, db_path: Path, index_dir: Path, *,
                      wiki: bool = True, force: bool = False, jobs: int = 4, client: Client | None = None,
                      progress=None, log=print) -> DefineResult:
    """Stage `define`; brings the profiles up to date first (force redoes only
    the definitions)."""
    prof, side = _update_profiles(conn, index_dir, force=False, log=log)
    fingerprint = _fingerprint(conn, wiki)
    if not force and db.get_fingerprint(conn, STAGE) == fingerprint:
        return DefineResult(skipped=True, profiles=prof)

    result = DefineResult(profiles=prof)
    side = side or _article_side(conn, index_dir)       # reused when the profiles were just rebuilt
    index, profiles, active, topics = side.index, side.profiles, side.active, side.topics
    labels = load_labels(conn)          # read now: the profiles stage has just rewritten the Wikipedia labels
    result.active = len(active)
    wiki_ids = dict(conn.execute("SELECT pref_label, concept_id FROM concepts WHERE source = 'wikipedia'"))
    leftovers = [t for t in topics if t.merged_into is None and t.title in wiki_ids]

    # 3. mined definitions
    docs = [d for (d,) in conn.execute("SELECT doc_id FROM documents WHERE text_status = 'ok' ORDER BY kind, doc_id")]
    rows = scan_library(db_path, labels, docs, jobs=jobs, progress=progress)
    result.candidates = len(rows)
    mined = {cid: kept for cid, cands in score_candidates(rows, index, profiles).items() if (kept := best(cands))}

    # 4. Wikipedia leads for active article concepts with neither a good mined
    # definition (best score >= WEAK_MINED) nor a merged topic.
    topic_defined = {t.merged_into for t in topics if t.merged_into is not None and t.lead}
    strong = {cid for cid, kept in mined.items() if kept[0].score >= WEAK_MINED}
    # Offline: only pages already cached in wiki_pages.
    client = (client or Client()) if wiki else None
    spelling = _spellings(conn)
    todo = {cid: list(dict.fromkeys(filter(None, (spelling.get(cid), label))))
            for cid, label in active.items() if cid not in strong and cid not in topic_defined}
    leads = lead_definitions(conn, index, profiles, todo, client)
    result.requests = client.requests if client else 0
    log(f"definitions: {len(mined)} concepts mined, {len(leads)} from Wikipedia leads")

    with conn:
        conn.execute("DELETE FROM concept_definitions WHERE source_kind IN ('mined', 'wikipedia')")
        conn.executemany(
            "INSERT INTO concept_definitions(concept_id, text, source_kind, doc_id, page_no, score) "
            "VALUES (?, ?, 'mined', ?, ?, ?)",
            [(cid, c.text, c.doc_id, c.page_no, c.score) for cid, kept in mined.items() for c in kept])
        wiki_rows = [(t.merged_into, t.lead, t.url, None, None, t.cos or 1.0)
                     for t in topics if t.merged_into is not None and t.lead]
        wiki_rows += [(wiki_ids[t.title], t.lead, t.url, None, None, 1.0) for t in leftovers if t.lead]
        wiki_rows += [(d.concept_id, d.text, d.url, d.revid, d.fetched_at, d.score) for d in leads]
        conn.executemany(
            "INSERT INTO concept_definitions(concept_id, text, source_kind, url, revid, fetched_at, score) "
            "VALUES (?, ?, 'wikipedia', ?, ?, ?, ?)", wiki_rows)

        # 5. primary: manual > mined (score >= WEAK_MINED) > wikipedia > weak mined
        choice: dict[int, tuple] = {}
        for rowid, cid, kind, score in conn.execute(
                "SELECT rowid, concept_id, source_kind, score FROM concept_definitions"):
            rank = {"manual": 0, "wikipedia": 2}.get(kind, 1 if (score or 0.0) >= WEAK_MINED else 3)
            key = (rank, -(score or 0.0), rowid)
            if cid not in choice or key < choice[cid][0]:
                choice[cid] = (key, rowid, kind)
        conn.execute("UPDATE concept_definitions SET is_primary = 0")
        conn.executemany("UPDATE concept_definitions SET is_primary = 1 WHERE rowid = ?",
                         [(v[1],) for v in choice.values()])
        result.primary = Counter(v[2] for cid, v in choice.items() if cid in active)
        db.set_fingerprint(conn, STAGE, fingerprint)

    result.mined_concepts = sum(1 for cid in mined if cid in active)
    result.mined = sum(len(v) for v in mined.values())
    result.lead_concepts = len({d.concept_id for d in leads} | (topic_defined & set(active)))
    result.defined = sum(result.primary.values())
    return result


@dataclass
class Definition:
    text: str
    source_kind: str
    doc_id: str | None
    page_no: int | None
    url: str | None
    score: float | None
    is_primary: bool
    title: str | None       # the source document's title, for mined ones


def definitions_of(conn: sqlite3.Connection, concept_id: int) -> list[Definition]:
    """A concept's definitions, the primary first."""
    rows = conn.execute(
        "SELECT f.text, f.source_kind, f.doc_id, f.page_no, f.url, f.score, f.is_primary, d.title "
        "FROM concept_definitions f LEFT JOIN documents d USING (doc_id) "
        "WHERE f.concept_id = ? ORDER BY f.is_primary DESC, f.source_kind = 'manual' DESC, "
        "f.source_kind = 'mined' DESC, f.score DESC", (concept_id,)).fetchall()
    return [Definition(*r[:6], bool(r[6]), r[7]) for r in rows]
