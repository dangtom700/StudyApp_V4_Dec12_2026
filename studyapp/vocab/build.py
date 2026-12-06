"""`studyapp vocab`: build the concept vocabulary from article keywords (M1).

harvest (doc_keywords, written by `studyapp enrich`) -> normalize -> acronyms
-> cluster -> hierarchy, written as concepts, concept_labels,
concept_relations, acronym_pairs, and doc_keywords.concept_id.

Rebuilt as a whole when its inputs change (article keywords or article
text; build_state 'vocab'), in one transaction. Concept ids are kept stable
across rebuilds -- a new concept takes the id of the old one it shares the
most labels with -- because tags and the owner's tag_review decisions refer
to them, and an owner's 'rejected' status is kept. Only source='article'
concepts are rebuilt; 'manual' and 'wikipedia' ones are left alone.
"""
from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass

from studyapp import db
from studyapp.vocab import acronyms as acr
from studyapp.vocab.cluster import MIN_SUPPORT, Vocabulary, build_vocabulary
from studyapp.vocab.hierarchy import broader_pairs, related_pairs

STAGE = "vocab"
VOCAB_VERSION = 3         # bump when normalize/cluster/hierarchy rules change (3: acronym spellings pool their votes)
ACRONYM_MIN_DOCS = 2       # pairs stored in acronym_pairs


@dataclass
class VocabResult:
    skipped: bool = False
    keyword_uses: int = 0
    concepts: int = 0
    active: int = 0
    labels: int = 0
    broader: int = 0
    related: int = 0
    acronym_pairs: int = 0
    reused_ids: int = 0


def _fingerprint(conn: sqlite3.Connection) -> str:
    h = hashlib.sha256(f"v{VOCAB_VERSION}|".encode())
    for row in conn.execute("SELECT k.doc_id, k.raw_keyword FROM doc_keywords k JOIN documents d USING (doc_id) "
                            "WHERE d.kind = 'article' ORDER BY 1, 2"):
        h.update("\t".join(row).encode() + b"\n")
    for (sha,) in conn.execute("SELECT t.text_sha256 FROM doc_text t JOIN documents d USING (doc_id) "
                               "WHERE d.kind = 'article' ORDER BY d.doc_id"):
        h.update(sha.encode())
    return h.hexdigest()


def _assign_ids(conn: sqlite3.Connection, vocab: Vocabulary) -> tuple[list[int], int]:
    """An id per new concept: the old article concept sharing the most labels, else a fresh one.

    Ties go to the old concept with more articles, then the older id: when
    concepts merge, the established one keeps its id (and the notes and
    verdicts that refer to it). The highest id used to win, which on
    2026-12-06 would have given merged TOPSIS and CAV (active, ids 961 and
    1502) the ids of one-article candidates."""
    old_of_label = dict(conn.execute(
        "SELECT l.label, l.concept_id FROM concept_labels l JOIN concepts c USING (concept_id) "
        "WHERE c.source = 'article'"))
    old_support = dict(conn.execute("SELECT concept_id, support FROM concepts WHERE source = 'article'"))
    votes = []
    for i, c in enumerate(vocab.concepts):
        tally = Counter(old_of_label[k] for k in c.labels if k in old_of_label)
        for old, n in tally.items():
            votes.append((n, c.support, -i, old_support.get(old, 0), -old, old, i))
    ids: list[int | None] = [None] * len(vocab.concepts)
    taken: set[int] = set()
    for *_, old, i in sorted(votes, reverse=True):          # strongest overlaps claim first
        if ids[i] is None and old not in taken:
            ids[i] = old
            taken.add(old)
    fresh = iter(db.new_concept_ids(conn, ids.count(None)))   # never a deleted concept's id
    ids = [i if i is not None else next(fresh) for i in ids]
    return ids, len(taken)


def build_vocab(conn: sqlite3.Connection, *, force: bool = False, progress=None) -> VocabResult:
    result = VocabResult()
    fingerprint = _fingerprint(conn)
    if not force and db.get_fingerprint(conn, STAGE) == fingerprint:
        return VocabResult(skipped=True)

    keywords = conn.execute("SELECT k.doc_id, k.raw_keyword FROM doc_keywords k JOIN documents d USING (doc_id) "
                            "WHERE d.kind = 'article'").fetchall()
    table = acr.collect(conn, progress=progress)
    vocab = build_vocabulary(keywords, table)
    ids, result.reused_ids = _assign_ids(conn, vocab)
    result.keyword_uses = len(keywords)

    with conn:   # one transaction: readers never see half a vocabulary
        status_of = dict(conn.execute("SELECT concept_id, status FROM concepts WHERE source = 'article'"))
        keep = set(ids)
        conn.executemany("DELETE FROM concepts WHERE concept_id = ?",
                         [(cid,) for cid in status_of if cid not in keep])
        conn.execute("DELETE FROM concept_relations WHERE src IN (SELECT concept_id FROM concepts WHERE source = 'article') "
                     "OR dst IN (SELECT concept_id FROM concepts WHERE source = 'article')")
        concept_rows, label_rows = [], []
        for cid, c in zip(ids, vocab.concepts):
            status = "active" if c.support >= MIN_SUPPORT else "candidate"
            if status_of.get(cid) == "rejected":
                status = "rejected"                        # the owner's decision stands
            concept_rows.append((cid, c.pref, "article", c.support, status))
            for label, freq in c.labels.items():
                kind = "pref" if label == c.pref else "acronym" if label in c.acronyms else "alt"
                label_rows.append((cid, label, kind, freq))
        conn.executemany(
            "INSERT INTO concepts(concept_id, pref_label, source, support, status) VALUES (?,?,?,?,?) "
            "ON CONFLICT(concept_id) DO UPDATE SET pref_label = excluded.pref_label, source = excluded.source, "
            "support = excluded.support, status = excluded.status", concept_rows)
        conn.executemany("DELETE FROM concept_labels WHERE concept_id = ?", [(cid,) for cid in ids])
        conn.executemany("INSERT INTO concept_labels(concept_id, label, kind, freq) VALUES (?,?,?,?)", label_rows)

        # Each author keyword points at its concept.
        conn.execute("UPDATE doc_keywords SET concept_id = NULL")
        conn.executemany("UPDATE doc_keywords SET concept_id = ? WHERE raw_keyword = ?",
                         [(ids[vocab.concept_of_key[key]], raw) for raw, key in vocab.key_of_raw.items()
                          if key in vocab.concept_of_key])

        # Relations among active concepts.
        active = {i for i, c in enumerate(vocab.concepts) if c.support >= MIN_SUPPORT
                  and status_of.get(ids[i]) != "rejected"}
        word_labels = {ids[i]: [k for k in vocab.concepts[i].labels if k not in vocab.concepts[i].acronyms]
                       for i in active}
        broader = broader_pairs(word_labels)
        doc_concepts: dict[str, set[int]] = defaultdict(set)
        for doc_id, raw in keywords:
            i = vocab.concept_of_key.get(vocab.key_of_raw.get(raw, ""))
            if i in active:
                doc_concepts[doc_id].add(ids[i])
        broader_set = {frozenset(p) for p in broader}
        related = [r for r in related_pairs(doc_concepts) if frozenset(r[:2]) not in broader_set]
        conn.executemany("INSERT INTO concept_relations(src, dst, rel, weight) VALUES (?,?, 'broader', 1.0)", broader)
        conn.executemany("INSERT INTO concept_relations(src, dst, rel, weight) VALUES (?,?, 'related', ?)", related)

        conn.execute("DELETE FROM acronym_pairs")
        pairs = [(short, long_key, table.surface.get(long_key, long_key), n)
                 for short, counts in table.counts.items() for long_key, n in counts.items() if n >= ACRONYM_MIN_DOCS]
        conn.executemany("INSERT INTO acronym_pairs VALUES (?,?,?,?)", pairs)
        db.set_fingerprint(conn, STAGE, fingerprint)

    result.concepts = len(vocab.concepts)
    result.active = len(active)
    result.labels = len(label_rows)
    result.broader, result.related, result.acronym_pairs = len(broader), len(related), len(pairs)
    return result


# --- lookups -----------------------------------------------------------------

@dataclass
class ConceptView:
    concept_id: int
    pref: str
    status: str
    support: int
    labels: list[tuple[str, str, int]]          # (label, kind, freq)
    broader: list[tuple[int, str]]
    narrower: list[tuple[int, str]]
    related: list[tuple[int, str, float]]


def find_concept(conn: sqlite3.Connection, text: str) -> int | None:
    """The concept whose label (or acronym) matches `text` after normalization."""
    from studyapp.vocab.normalize import acronym_key, label_key
    for key in (label_key(text), acronym_key(text)):
        if key:
            row = conn.execute("SELECT concept_id FROM concept_labels WHERE label = ? ORDER BY freq DESC", (key,)).fetchone()
            if row:
                return row[0]
    return None


def concept_view(conn: sqlite3.Connection, concept_id: int) -> ConceptView:
    pref, status, support = conn.execute(
        "SELECT pref_label, status, support FROM concepts WHERE concept_id = ?", (concept_id,)).fetchone()
    labels = conn.execute("SELECT label, kind, freq FROM concept_labels WHERE concept_id = ? "
                          "ORDER BY kind = 'pref' DESC, freq DESC, label", (concept_id,)).fetchall()
    rel = lambda sql: conn.execute(sql, (concept_id,)).fetchall()  # noqa: E731
    return ConceptView(
        concept_id, pref, status, support, labels,
        broader=rel("SELECT c.concept_id, c.pref_label FROM concept_relations r JOIN concepts c ON c.concept_id = r.dst "
                    "WHERE r.src = ? AND r.rel = 'broader'"),
        narrower=rel("SELECT c.concept_id, c.pref_label FROM concept_relations r JOIN concepts c ON c.concept_id = r.src "
                     "WHERE r.dst = ? AND r.rel = 'broader' ORDER BY c.support DESC"),
        related=rel("SELECT c.concept_id, c.pref_label, r.weight FROM concept_relations r JOIN concepts c "
                    "ON c.concept_id = r.dst WHERE r.src = ? AND r.rel = 'related' ORDER BY r.weight DESC"),
    )
