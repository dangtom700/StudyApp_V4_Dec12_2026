"""Content fingerprints that survive compression (V2 src/modules/dedupe_pdf.py).

Ghostscript re-encodes images and subsets fonts but leaves the text layer, so
two copies of a book (compressed and original) share their text even though
their bytes differ. The fingerprint is taken from the canonical form of the
first FINGERPRINT_WORDS words: NFKC, casefold, punctuation dropped, whitespace
collapsed. A word cap, not a character cap, so both sides are cut at the same word.

The fuzzy tier's sketch is built with the fingerprint, from the same canonical
text. Its length band is narrow, but every book reaches the word cap, so a long
incoming document is compared with thousands of library documents: building
their sketches on first use made the first dedupe after a big ingest take tens
of minutes.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import struct
import unicodedata

FINGERPRINT_WORDS = 20_000
READ_CHARS = 300_000         # enough raw text to yield FINGERPRINT_WORDS words
MIN_CHARS_FOR_TEXT = 400     # below this there is no usable text layer (a scan)
MIN_WORDS_FOR_FUZZY = 300
SHINGLE_K = 5
SKETCH_SIZE = 256

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_SPACE = re.compile(r"\s+")


def canonical(raw: str) -> str:
    text = unicodedata.normalize("NFKC", raw).casefold()
    text = _SPACE.sub(" ", _PUNCT.sub(" ", text)).strip()
    return " ".join(text.split()[:FINGERPRINT_WORDS])


def text_sha(canon: str) -> str | None:
    """sha256 of the canonical text, or None when there is too little of it."""
    return hashlib.sha256(canon.encode("utf-8")).hexdigest() if len(canon) >= MIN_CHARS_FOR_TEXT else None


def sketch(canon: str) -> list[int]:
    """Bottom-k sketch of 5-word shingles: a fixed-size Jaccard estimator."""
    words = canon.split()
    if len(words) < max(SHINGLE_K, MIN_WORDS_FOR_FUZZY):
        return []
    hashes = {
        int.from_bytes(hashlib.blake2b(" ".join(words[i:i + SHINGLE_K]).encode(), digest_size=8).digest(), "big")
        for i in range(len(words) - SHINGLE_K + 1)
    }
    return sorted(hashes)[:SKETCH_SIZE]


def jaccard(a: list[int], b: list[int]) -> float:
    """Bottom-k estimate: of the k smallest hashes of the union, the share in both."""
    if not a or not b:
        return 0.0
    k = min(len(a), len(b), SKETCH_SIZE)
    sa, sb = set(a), set(b)
    union = sorted(sa | sb)[:k]
    return sum(1 for h in union if h in sa and h in sb) / k


def pack(sk: list[int]) -> bytes:
    return struct.pack(f"<{len(sk)}Q", *sk)


def unpack(blob: bytes | None) -> list[int] | None:
    return None if blob is None else list(struct.unpack(f"<{len(blob) // 8}Q", blob))


def update_fingerprints(conn: sqlite3.Connection, progress=None) -> int:
    """Fingerprint (text hash, length, sketch) every document whose text changed
    since, or whose row has no sketch yet (rows from before sketches were built
    here). Returns how many."""
    current = dict(conn.execute("SELECT doc_id, text_sha256 FROM doc_text").fetchall())
    stored = {d: sha for d, sha, has_sketch in conn.execute(
        "SELECT doc_id, text_sha256, sketch IS NOT NULL FROM doc_fingerprints") if has_sketch}
    todo = sorted(d for d, sha in current.items() if stored.get(d) != sha)
    for i, doc_id in enumerate(todo, 1):
        raw = conn.execute("SELECT substr(text, 1, ?) FROM doc_text WHERE doc_id = ?", (READ_CHARS, doc_id)).fetchone()[0]
        canon = canonical(raw)
        conn.execute(
            "INSERT INTO doc_fingerprints(doc_id, text_sha256, canon_sha, n_chars, sketch) VALUES (?,?,?,?,?) "
            "ON CONFLICT(doc_id) DO UPDATE SET text_sha256 = excluded.text_sha256, "
            "canon_sha = excluded.canon_sha, n_chars = excluded.n_chars, sketch = excluded.sketch",
            (doc_id, current[doc_id], text_sha(canon), len(canon), pack(sketch(canon))),
        )
        if i % 500 == 0:
            conn.commit()
            if progress:
                progress(i, len(todo))
    conn.commit()
    return len(todo)


def library_sketch(conn: sqlite3.Connection, doc_id: str) -> list[int]:
    """A library document's sketch: stored by update_fingerprints, which dedupe
    runs first; built and stored here only for a row that lacks one."""
    row = conn.execute("SELECT sketch FROM doc_fingerprints WHERE doc_id = ?", (doc_id,)).fetchone()
    cached = unpack(row[0]) if row else None
    if cached is not None:
        return cached
    raw = conn.execute("SELECT substr(text, 1, ?) FROM doc_text WHERE doc_id = ?", (READ_CHARS, doc_id)).fetchone()
    sk = sketch(canonical(raw[0])) if raw else []
    conn.execute("UPDATE doc_fingerprints SET sketch = ? WHERE doc_id = ?", (pack(sk), doc_id))
    return sk
