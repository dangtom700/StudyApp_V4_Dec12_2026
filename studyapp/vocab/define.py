"""M2: concept profiles, definitions and the Wikipedia fallback (`studyapp define`).

1. Profiles of the active article concepts (vocab/profiles.py).
2. V2's Wikipedia topics (table wiki_topics, imported from legacy/wiki_topics):
   merged into an article concept by label or profile, or kept as
   source='wikipedia' concepts with their own profiles (wikipedia.py).
   All profiles are saved next to the index (concept_profiles.npz).
3. Definitions mined from every page of every document (definitions.py).
4. For active article concepts still without a definition: the Wikipedia
   lead paragraph, when relevant (wikipedia.py; skipped with wiki=False).
5. One primary definition per concept: manual, else the best mined one, else
   Wikipedia.

Mined and Wikipedia definitions are replaced on every run; 'manual' ones are
the owner's and are never touched. Skipped when the vocabulary, the index, the
topics and DEFINITIONS_VERSION are unchanged (fingerprint 'definitions').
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
from studyapp.use.query import load_index
from studyapp.vocab.definitions import best, load_labels, scan_library, score_candidates
from studyapp.vocab.normalize import label_key
from studyapp.vocab.profiles import add_rows, build_profiles, save_profiles
from studyapp.vocab.wikipedia import Client, import_topics, lead_definitions, load_topics, match_topics, topics_digest

STAGE = "definitions"
DEFINITIONS_VERSION = 3
WEAK_MINED = 0.2            # best mined score below this: a relevant Wikipedia lead becomes primary instead


@dataclass
class DefineResult:
    skipped: bool = False
    active: int = 0                     # active article concepts
    mined_concepts: int = 0             # ... with a mined definition
    mined: int = 0                      # mined definitions kept (<= 3 per concept)
    candidates: int = 0
    topics: int = 0
    topics_by_label: int = 0
    topics_by_profile: int = 0
    wiki_concepts: int = 0
    lead_concepts: int = 0              # article concepts defined by a Wikipedia lead (API or topic)
    defined: int = 0                    # active article concepts with any definition
    requests: int = 0
    primary: Counter = field(default_factory=Counter)


class NoTopics(RuntimeError):
    """No Wikipedia topics to build from, yet Wikipedia concepts exist: going on
    would delete them all, with their tags."""


def _fingerprint(conn: sqlite3.Connection, wiki: bool) -> str:
    return (f"v{DEFINITIONS_VERSION}/{db.get_fingerprint(conn, 'vocab')}/{db.get_fingerprint(conn, 'vectors')}"
            f"/{'wiki' if wiki else 'offline'}/topics:{topics_digest(conn)}")


def adopt_topics(conn: sqlite3.Connection) -> bool:
    """After the first import of the topics into wiki_topics: a fingerprint
    recorded before the topics were part of it is brought up to date, since
    the run that recorded it read these same files (legacy/wiki_topics).
    Saves a ~25 min rerun that would change nothing. True if it was updated."""
    done = db.get_fingerprint(conn, STAGE)
    if not done or "/topics:" in done:
        return False
    for wiki in (True, False):
        if done == _fingerprint(conn, wiki).rsplit("/topics:", 1)[0]:
            db.set_fingerprint(conn, STAGE, _fingerprint(conn, wiki))
            return True
    return False                 # stale anyway: the next `define` rebuilds


def profiles_current(conn: sqlite3.Connection) -> bool:
    """Were the saved profiles built from the current vocabulary and index?"""
    done = db.get_fingerprint(conn, STAGE) or ""
    return f"/{db.get_fingerprint(conn, 'vocab')}/{db.get_fingerprint(conn, 'vectors')}/" in done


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


def _row(vec: dict, n: int) -> sp.csr_matrix:
    cols = np.fromiter(vec.keys(), dtype=np.int64, count=len(vec))
    vals = np.fromiter(vec.values(), dtype=np.float64, count=len(vec))
    return sp.csr_matrix((vals, (np.zeros(len(vec), dtype=np.int64), cols)), shape=(1, n))


def build_definitions(conn: sqlite3.Connection, db_path: Path, index_dir: Path, topics_dir: Path | None, *,
                      wiki: bool = True, force: bool = False, jobs: int = 4, client: Client | None = None,
                      progress=None, log=print) -> DefineResult:
    """topics_dir, optional: V2's topic files, imported into wiki_topics first
    (additive). The topics are then read from the database, so the folder may
    be gone."""
    result = DefineResult()
    if topics_dir is not None and import_topics(conn, topics_dir):
        conn.commit()
    if not conn.execute("SELECT 1 FROM wiki_topics LIMIT 1").fetchone():
        n = conn.execute("SELECT count(*) FROM concepts WHERE source = 'wikipedia'").fetchone()[0]
        if n:
            raise NoTopics(f"no Wikipedia topics in the database, but {n:,} Wikipedia concepts: rebuilding would "
                           f"delete them and their tags. Run `studyapp import-legacy` (legacy/wiki_topics) first.")
    fingerprint = _fingerprint(conn, wiki)
    if not force and db.get_fingerprint(conn, STAGE) == fingerprint:
        return DefineResult(skipped=True)

    index = load_index(index_dir)
    profiles = build_profiles(conn, index)
    active = dict(conn.execute("SELECT concept_id, pref_label FROM concepts "
                               "WHERE status = 'active' AND source = 'article'"))
    result.active = len(active)
    labels = load_labels(conn)
    article_labels = {k: c for k, c in labels.items() if c in active}
    log(f"profiles: {len(profiles.concept_ids)} concepts")

    # 2. V2's topics
    topics = load_topics(conn, index)
    match_topics(topics, profiles, article_labels)
    leftovers = [t for t in topics if t.merged_into is None]
    result.topics = len(topics)
    result.topics_by_label = sum(t.how == "label" for t in topics)
    result.topics_by_profile = sum(t.how == "profile" for t in topics)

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
        # Wikipedia concepts: ids follow their title; a rejected one stays rejected.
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
        result.wiki_concepts = len(leftovers)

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

    # Profiles of the Wikipedia concepts, next to the article ones. Saved
    # before the fingerprint is recorded: an interrupted run must not be
    # remembered as done with stale profiles on disk (the tagger reads them).
    n = len(index.stems)
    profiles = add_rows(profiles, {wiki_ids[t.title]: _row(t.vec, n) for t in leftovers if t.vec})
    save_profiles(profiles, index_dir)
    with conn:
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
