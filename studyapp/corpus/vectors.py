"""Document TF-IDF vectors (docs/architecture.md L1 "Vectors").

Two steps, both incremental:

1. update_terms: tokenize each document's text once (text.tokenize) and store
   its stem counts in doc_terms, keyed by the text hash it came from.
2. build_index: from doc_terms, build one sparse doc x stem matrix and save it
   under data/vectors/ (.npz + stem/doc lists). Skipped when the inputs and
   parameters match the last build (build_state 'vectors').

Weights: sublinear TF-IDF, (1 + ln tf) * idf with idf = ln((N+1)/(df+1)) + 1,
L2-normalized per document. V3 ranked by raw-count cosine: its idf term was
multiplied by a stem's share of the whole corpus (~1e-5), so it had no effect
and common stems counted as much as specific ones.

Memory: the vocabulary keeps stems in >= VOCAB_MIN_DF documents; each
document keeps its DOC_MAX_TERMS heaviest stems (its
norm is taken before truncation, so scores stay comparable). That bounds the
matrix to ~18.5k x 2,000 nonzeros: a chunks x stems matrix for the whole
library would not fit in memory.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import sqlite3
import zlib
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import numpy as np
import scipy.sparse as sp

from studyapp import db
from studyapp.text import tokenize
from studyapp.use.query import BUILDING

VOCAB_MIN_DF = 3
# No upper cutoff: idf already discounts common stems, and a cutoff drops them
# from prompts entirely (in an article-heavy corpus "control" and "model" pass 90%).
VOCAB_MAX_DF = 1.0
DOC_MAX_TERMS = 2000
STAGE = "vectors"
INDEX_VERSION = 1      # bump when the weighting or file layout changes


# --- doc_terms ----------------------------------------------------------------

def encode_terms(freq: dict[str, int]) -> bytes:
    return zlib.compress("\n".join(f"{s}\t{n}" for s, n in sorted(freq.items())).encode("utf-8"))


def decode_terms(blob: bytes) -> dict[str, int]:
    text = zlib.decompress(blob).decode("utf-8")
    return {s: int(n) for s, n in (line.split("\t") for line in text.split("\n") if line)}


def _terms_job(job: tuple[str, str]) -> tuple[str, int, bytes]:
    doc_id, text = job
    freq = tokenize(text)
    return doc_id, sum(freq.values()), encode_terms(freq)


def _run(jobs_iter: Iterator[tuple[str, str]], jobs: int, window: int):
    if jobs <= 1:
        yield from map(_terms_job, jobs_iter)
        return
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        pending = deque(pool.submit(_terms_job, j) for j in itertools.islice(jobs_iter, max(window, jobs)))
        while pending:
            result = pending.popleft().result()
            nxt = next(jobs_iter, None)
            if nxt is not None:
                pending.append(pool.submit(_terms_job, nxt))
            yield result


def update_terms(conn: sqlite3.Connection, jobs: int = 0, batch: int = 50, progress=None) -> tuple[int, int]:
    """Tokenize every usable document whose text changed since its counts were
    stored. Returns (updated, unchanged)."""
    current = dict(conn.execute(
        "SELECT d.doc_id, t.text_sha256 FROM documents d JOIN doc_text t USING (doc_id) "
        "WHERE d.text_status = 'ok'"
    ).fetchall())
    stored = dict(conn.execute("SELECT doc_id, text_sha256 FROM doc_terms").fetchall())
    stale = [d for d in stored if d not in current]
    conn.executemany("DELETE FROM doc_terms WHERE doc_id = ?", [(d,) for d in stale])
    conn.commit()
    todo =sorted(d for d, sha in current.items() if stored.get(d) != sha)

    def texts() -> Iterator[tuple[str, str]]:
        for doc_id in todo:
            yield doc_id, conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()[0]

    jobs = jobs or max(1, (os.cpu_count() or 2) - 1)
    for i, (doc_id, n_tokens, blob) in enumerate(_run(texts(), jobs, batch), 1):
        conn.execute(
            "INSERT INTO doc_terms(doc_id, text_sha256, n_tokens, terms) VALUES (?,?,?,?) "
            "ON CONFLICT(doc_id) DO UPDATE SET text_sha256 = excluded.text_sha256, "
            "n_tokens = excluded.n_tokens, terms = excluded.terms",
            (doc_id, current[doc_id], n_tokens, blob),
        )
        # Commit per document: the write lock is held for one insert, never
        # while tokenizing, so an ingest running alongside is not blocked.
        conn.commit()
        if progress and i % batch == 0:
            progress(i, len(todo))
    if progress:
        progress(len(todo), len(todo))
    return len(todo), len(current) - len(todo)


# --- The index ------------------------------------------------------------------

@dataclass
class BuildInfo:
    skipped: bool
    n_docs: int = 0
    n_stems: int = 0
    nnz: int = 0


def index_dir(db_path: Path) -> Path:
    return Path(db_path).parent / "vectors"


def _fingerprint(conn: sqlite3.Connection) -> str:
    h = hashlib.sha256(f"v{INDEX_VERSION}|{VOCAB_MIN_DF}|{VOCAB_MAX_DF}|{DOC_MAX_TERMS}\n".encode())
    for doc_id, sha in conn.execute("SELECT doc_id, text_sha256 FROM doc_terms ORDER BY doc_id"):
        h.update(f"{doc_id}\t{sha}\n".encode())
    return h.hexdigest()


def build_index(conn: sqlite3.Connection, out_dir: Path, force: bool = False) -> BuildInfo:
    fingerprint = _fingerprint(conn)
    if (not force and db.get_fingerprint(conn, STAGE) == fingerprint and (out_dir / "doc_tfidf.npz").is_file()
            and not (out_dir / BUILDING).exists()):
        return BuildInfo(skipped=True)

    rows = lambda: conn.execute("SELECT doc_id, terms FROM doc_terms ORDER BY doc_id")  # noqa: E731

    # Pass 1: document frequencies.
    df: Counter[str] = Counter()
    doc_ids: list[str] = []
    for doc_id, blob in rows():
        df.update(decode_terms(blob).keys())
        doc_ids.append(doc_id)
    n = len(doc_ids)
    max_df = VOCAB_MAX_DF * n
    stems = sorted(s for s, c in df.items() if VOCAB_MIN_DF <= c <= max_df)
    col = {s: i for i, s in enumerate(stems)}
    idf = np.array([math.log((n + 1) / (df[s] + 1)) + 1 for s in stems], dtype=np.float32)
    del df

    # Pass 2: weighted, normalized, truncated rows.
    indptr, indices, data = [0], [], []
    for _, blob in rows():
        freq = decode_terms(blob)
        cols = np.fromiter((col[s] for s in freq if s in col), dtype=np.int32)
        tf = np.fromiter((c for s, c in freq.items() if s in col), dtype=np.float32)
        w = (1 + np.log(tf)) * idf[cols] if len(cols) else tf
        norm = float(np.linalg.norm(w)) or 1.0
        if len(w) > DOC_MAX_TERMS:
            keep = np.argpartition(w, -DOC_MAX_TERMS)[-DOC_MAX_TERMS:]
            cols, w = cols[keep], w[keep]
        order = np.argsort(cols)
        indices.append(cols[order])
        data.append((w[order] / norm).astype(np.float32))
        indptr.append(indptr[-1] + len(cols))

    matrix = sp.csr_matrix(
        (np.concatenate(data) if data else np.zeros(0, np.float32),
         np.concatenate(indices) if indices else np.zeros(0, np.int32),
         np.array(indptr, dtype=np.int64)),
        shape=(n, len(stems)),
    )

    # Every file is written under a temporary name first, then all are swapped
    # in while BUILDING exists: a reader (query.check_index_files) refuses
    # the directory until the set is whole again. The fingerprint comes last.
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = {name: out_dir / f"{name}.tmp" for name in ("doc_tfidf.npz", "idf.npy", "stems.json", "doc_ids.json")}
    with open(tmp["doc_tfidf.npz"], "wb") as f:
        sp.save_npz(f, matrix)
    with open(tmp["idf.npy"], "wb") as f:
        np.save(f, idf)
    tmp["stems.json"].write_text(json.dumps(stems), encoding="utf-8")
    tmp["doc_ids.json"].write_text(json.dumps(doc_ids), encoding="utf-8")
    (out_dir / BUILDING).touch()
    for name, path in tmp.items():
        os.replace(path, out_dir / name)
    (out_dir / BUILDING).unlink()
    db.set_fingerprint(conn, STAGE, fingerprint)
    conn.commit()
    return BuildInfo(skipped=False, n_docs=n, n_stems=len(stems), nnz=matrix.nnz)
