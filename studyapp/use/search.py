"""Full-text search with concept facets (ARCHITECTURE.md L4 "Search"; `studyapp search`).

Exact words and phrases, unlike `studyapp query`, which ranks whole documents
by TF-IDF similarity to a prompt. FTS5 ranks matching chunks by BM25; each
document is shown once, at its best chunk, with the page and the sentence that
holds most of the query's words.

Query syntax: plain words are all required (`fuel cell degradation`), in any
order; "quoted phrases" must appear as written. A query that uses FTS5 syntax
itself (AND, OR, NOT, NEAR, *, column filters, parentheses) is passed through
unchanged. Words are stemmed (porter), so `cells` finds `cell`.

Reference lists match everything (they are dense with title words): a document
whose matching chunks are all reference lists ranks after the others, as a
"cites" match.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from studyapp.text import tokenize
from studyapp.use.passages import SNIPPET_CHARS, TITLE_BLOCK_CHARS, _sentences, is_reference_text

MAX_CHUNKS = 3000         # best-ranked chunks considered; documents are grouped from these
_OPERATOR_RE = re.compile(r'\b(?:AND|OR|NOT|NEAR)\b|[*():^]|"')
_PHRASE_RE = re.compile(r'"([^"]+)"')
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_WS_RE = re.compile(r"\s+")


@dataclass
class SearchHit:
    doc_id: str
    kind: str
    title: str | None
    score: float              # -bm25 of the best chunk: higher is better
    n_chunks: int             # matching chunks among those considered
    chunk_seq: int
    page: int | None          # the snippet's page
    snippet: str
    in_references: bool = False


@dataclass
class SearchResult:
    query: str                # the FTS5 query that ran
    hits: list[SearchHit]
    n_chunks: int             # matching chunks considered (capped at MAX_CHUNKS)
    capped: bool
    facets: list[tuple[int, str, int]] = field(default_factory=list)   # (concept, label, documents)


def fts_query(text: str) -> str:
    """User text -> an FTS5 query. FTS5 syntax passes through unless it only
    contains quoted phrases; anything else becomes required quoted words, so
    `PEM-fuel cell` can't be read as a column filter or an operator."""
    text = text.strip()
    if _OPERATOR_RE.search(_PHRASE_RE.sub(" ", text)):
        return text
    phrases = [" ".join(_WORD_RE.findall(p)) for p in _PHRASE_RE.findall(text)]
    words = _WORD_RE.findall(_PHRASE_RE.sub(" ", text))
    return " ".join([f'"{p}"' for p in phrases if p] + [f'"{w}"' for w in words])


def _snippet(chunk: str, stems: set[str], chunk_start: int) -> tuple[int, str]:
    """(offset in chunk, text) of the sentence holding most query stems."""
    best, span = -1.0, (0, min(len(chunk), SNIPPET_CHARS))
    for s, e in _sentences(chunk):
        found = stems & tokenize(chunk[s:e]).keys()
        weight = len(found) * (0.1 if chunk_start + s < TITLE_BLOCK_CHARS else 1.0)
        if weight > best:
            best, span = weight, (s, e)
    s, e = span
    words = _WS_RE.sub(" ", chunk[s:e].replace("\xad", "")).strip().split(" ")
    if len(" ".join(words)) > SNIPPET_CHARS:
        first = next((i for i, w in enumerate(words) if stems & tokenize(w).keys()), 0)
        first = max(0, first - 4)
        cut = " ".join(words[first:])[:SNIPPET_CHARS].rsplit(" ", 1)[0]
        return s, ("… " if first else "") + cut + " …"
    return s, " ".join(words)


def search(conn: sqlite3.Connection, text: str, *, top: int = 20, kind: str | None = None,
           concept_id: int | None = None, year_from: int | None = None, year_to: int | None = None,
           facets: int = 10) -> SearchResult:
    q = fts_query(text)
    if not q:
        return SearchResult(q, [], 0, False)
    # Kind and year filter in SQL, before the MAX_CHUNKS cap, so that e.g. books
    # are not crowded out of a common phrase by articles.
    where, params = ["chunks_fts MATCH ?"], []
    joins = "JOIN chunks c ON c.chunk_id = f.rowid"
    if kind:
        joins += " JOIN documents d ON d.doc_id = c.doc_id"
        where.append("d.kind = ?")
        params.append(kind)
    if year_from is not None or year_to is not None:
        joins += " JOIN article_meta m ON m.doc_id = c.doc_id"
        if year_from is not None:
            where.append("m.year >= ?")
            params.append(year_from)
        if year_to is not None:
            where.append("m.year <= ?")
            params.append(year_to)
    sql = (f"SELECT f.rowid, bm25(chunks_fts), c.doc_id, c.seq, c.char_start, c.char_end, c.page_start "
           f"FROM chunks_fts f {joins} WHERE {' AND '.join(where)} ORDER BY rank LIMIT ?")
    try:
        rows = conn.execute(sql, (q, *params, MAX_CHUNKS)).fetchall()
    except sqlite3.OperationalError:
        # Looked like FTS5 syntax but isn't (`Note: fuel cell`, an unbalanced quote): plain words.
        q = " ".join(f'"{w}"' for w in _WORD_RE.findall(text))
        if not q:
            return SearchResult(q, [], 0, False)
        rows = conn.execute(sql, (q, *params, MAX_CHUNKS)).fetchall()
    capped = len(rows) == MAX_CHUNKS

    docs = {d: (k, t, y) for d, k, t, y in _doc_info(conn, {r[2] for r in rows})}
    if concept_id is not None:
        tagged = _chunks_with(conn, [r[0] for r in rows], concept_id)
        rows = [r for r in rows if r[0] in tagged]
    rows = [r for r in rows if r[2] in docs and _keep(docs[r[2]], kind, year_from, year_to)]

    by_doc: dict[str, list[tuple]] = {}
    for r in rows:
        by_doc.setdefault(r[2], []).append(r)          # rank order is kept within each document
    stems = set(tokenize(" ".join(_WORD_RE.findall(text))))
    hits: list[SearchHit] = []
    for doc_id, chunks in by_doc.items():
        if len(hits) >= top * 3:                       # enough to fill `top` after the reference demotion
            break
        (body,) = conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()
        best = next((c for c in chunks if not is_reference_text(body[c[4]:c[5]])), None)
        in_refs = best is None
        _, bm25, _, seq, a, b, page_start = best or chunks[0]
        offset, snippet = _snippet(body[a:b], stems, a)
        page = body.count("\f", 0, a + offset) + 1 if page_start is not None else None
        k, title, _ = docs[doc_id]
        hits.append(SearchHit(doc_id, k, title, -bm25, len(chunks), seq, page, snippet, in_refs))
    hits.sort(key=lambda h: (h.in_references, -h.score))

    result = SearchResult(q, hits[:top], len(rows), capped)
    if facets and rows:
        result.facets = _facets(conn, [r[0] for r in rows], facets)
    return result


def _doc_info(conn: sqlite3.Connection, doc_ids: set[str]):
    ids = list(doc_ids)
    for i in range(0, len(ids), 900):
        part = ids[i:i + 900]
        yield from conn.execute(
            f"SELECT d.doc_id, d.kind, d.title, m.year FROM documents d LEFT JOIN article_meta m USING (doc_id) "
            f"WHERE d.doc_id IN ({','.join('?' * len(part))})", part)


def _keep(info: tuple, kind: str | None, year_from: int | None, year_to: int | None) -> bool:
    k, _, year = info
    if kind and k != kind:
        return False
    if year_from is not None and (year is None or year < year_from):
        return False
    if year_to is not None and (year is None or year > year_to):
        return False
    return True


def _chunks_with(conn: sqlite3.Connection, chunk_ids: list[int], concept_id: int) -> set[int]:
    out: set[int] = set()
    for i in range(0, len(chunk_ids), 900):
        part = chunk_ids[i:i + 900]
        out.update(c for (c,) in conn.execute(
            f"SELECT chunk_id FROM chunk_concepts WHERE concept_id = ? AND chunk_id IN ({','.join('?' * len(part))})",
            [concept_id, *part]))
    return out


def _facets(conn: sqlite3.Connection, chunk_ids: list[int], n: int) -> list[tuple[int, str, int]]:
    """Concepts tagged on the matching chunks, by how many matching documents have them."""
    docs_of: dict[int, set[str]] = {}
    for i in range(0, len(chunk_ids), 900):
        part = chunk_ids[i:i + 900]
        for cid, doc_id in conn.execute(
                f"SELECT t.concept_id, c.doc_id FROM chunk_concepts t JOIN chunks c USING (chunk_id) "
                f"WHERE t.chunk_id IN ({','.join('?' * len(part))})", part):
            docs_of.setdefault(cid, set()).add(doc_id)
    labels = dict(conn.execute("SELECT concept_id, pref_label FROM concepts WHERE status = 'active'"))
    ranked = sorted(((cid, labels[cid], len(d)) for cid, d in docs_of.items() if cid in labels),
                    key=lambda f: (-f[2], f[1]))
    return ranked[:n]
