"""Document tags as the owner sees them, and the review queue (ARCHITECTURE.md L3).

The owner's verdicts live in tag_review, which no rebuild touches; they are
applied when tags are read: a rejected tag disappears, an accepted one is
shown even if the tagger no longer produces it. Machine tags whose score
falls in REVIEW_BAND (not clearly right, not clearly noise) and that have no
verdict yet make up the review queue.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

REVIEW_BAND = (1.0, 1.6)       # inferred-tag scores worth a look (calibrated on the full library)


@dataclass
class Tag:
    concept_id: int
    label: str
    score: float | None
    origin: str              # author | inferred | owner
    coverage: float | None
    first_chunk: int | None
    first_page: int | None
    verdict: str | None


def tags_of(conn: sqlite3.Connection, doc_id: str) -> list[Tag]:
    verdict = dict(conn.execute("SELECT concept_id, verdict FROM tag_review WHERE doc_id = ?", (doc_id,)))
    rows = conn.execute(
        "SELECT t.concept_id, c.pref_label, t.score, t.origin, t.coverage, t.first_chunk, ch.page_start "
        "FROM doc_concepts t JOIN concepts c USING (concept_id) "
        "LEFT JOIN chunks ch ON ch.doc_id = t.doc_id AND ch.seq = t.first_chunk "
        "LEFT JOIN concept_stats s ON s.concept_id = t.concept_id "
        "WHERE t.doc_id = ? AND c.status = 'active' "
        "ORDER BY t.origin = 'author' DESC, t.score * coalesce(s.weight, 1) DESC", (doc_id,)).fetchall()
    out, seen = [], set()
    for cid, label, score, origin, coverage, first, page in rows:
        if verdict.get(cid) == "reject" or cid in seen:
            continue
        seen.add(cid)
        out.append(Tag(cid, label, score, origin, coverage, first, page, verdict.get(cid)))
    for cid, v in verdict.items():
        if v == "accept" and cid not in seen:
            row = conn.execute("SELECT pref_label FROM concepts WHERE concept_id = ? AND status != 'rejected'",
                               (cid,)).fetchone()
            if row:
                out.append(Tag(cid, row[0], None, "owner", None, None, None, v))
    return out


@dataclass
class Pending:
    doc_id: str
    title: str | None
    kind: str
    concept_id: int
    label: str
    score: float
    first_page: int | None


def review_queue(conn: sqlite3.Connection, top: int = 50, band: tuple[float, float] = REVIEW_BAND) -> list[Pending]:
    return [Pending(*r) for r in conn.execute(
        "SELECT t.doc_id, d.title, d.kind, t.concept_id, c.pref_label, t.score, ch.page_start "
        "FROM doc_concepts t JOIN documents d USING (doc_id) JOIN concepts c USING (concept_id) "
        "LEFT JOIN chunks ch ON ch.doc_id = t.doc_id AND ch.seq = t.first_chunk "
        "WHERE t.origin = 'inferred' AND t.score >= ? AND t.score < ? AND c.status = 'active' "
        "AND NOT EXISTS (SELECT 1 FROM tag_review r WHERE r.doc_id = t.doc_id AND r.concept_id = t.concept_id) "
        "AND NOT EXISTS (SELECT 1 FROM doc_concepts a WHERE a.doc_id = t.doc_id AND a.concept_id = t.concept_id "
        "                AND a.origin = 'author') "
        "ORDER BY t.score DESC, t.doc_id, t.concept_id LIMIT ?", (*band, top))]


def set_verdict(conn: sqlite3.Connection, doc_id: str, concept_id: int, verdict: str) -> None:
    if verdict not in ("accept", "reject"):
        raise ValueError(verdict)
    with conn:
        conn.execute("INSERT INTO tag_review(doc_id, concept_id, verdict, at) VALUES (?,?,?,?) "
                     "ON CONFLICT(doc_id, concept_id) DO UPDATE SET verdict = excluded.verdict, at = excluded.at",
                     (doc_id, concept_id, verdict, datetime.now(timezone.utc).isoformat(timespec="seconds")))
