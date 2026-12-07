"""Concept tags per chunk (docs/architecture.md L3), rolled up per document.

Two signals per (chunk, concept):

- lexical: how many times a label of the concept occurs in the chunk
  (longest match first, words singularized, so "fuel cells" counts for
  "fuel cell"); an acronym label counts only where the text writes it in
  capitals ("SOC", not "soc" inside a word list);
- vector: cosine between the chunk (weighted like the index) and the
  concept's profile, as one sparse chunks x stems . stems x concepts product
  per document.

`signals()` computes both once; `score_chunk()` turns them into tags:
score = alpha ln(1 + lex) + beta vec, kept if lex >= 1 or vec >= tau, top k
per chunk. Wikipedia concepts count at wiki_weight, and only on chunks where
no article concept reaches tau. Keeping the raw signals separate lets the
evaluation (index/evaluate.py) tune alpha, beta and tau without re-reading
text.

The stage (`tag_library`, `studyapp tag`) writes chunk_concepts and
doc_concepts per document; articles also get their author keywords as
origin='author' tags. Incremental per document (stage_state 'tags', marked
with db.chunk_key and the tagging fingerprint: a re-extracted document, whose
chunks get new ids, is retagged; a new vocabulary, profiles or parameters
retag everything).
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import sqlite3
import unicodedata
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import scipy.sparse as sp

from studyapp import db
from studyapp.index.rollup import DocTag, broader_map, concept_weights, rollup
from studyapp.text import tokenize
from studyapp.use.query import check_index_files
from studyapp.vocab.normalize import singularize
from studyapp.vocab.profiles import Profiles, digest, load_profiles, restrict

STAGE = "tags"
TAGGER_VERSION = 2
MAX_LABEL_WORDS = 8
MIN_SIGNAL_VEC = 0.03       # signals kept for scoring: lex >= 1 or vec >= this ...
MAX_SIGNALS = 40            # ... at most this many per chunk (plus any further label hits)
IN_FLIGHT_PER_JOB = 4       # batches queued per worker


@dataclass(frozen=True)
class Params:
    alpha: float = 0.5      # weight of ln(1 + label hits)
    beta: float = 4.0       # weight of the profile cosine
    tau: float = 0.15       # profile cosine that tags a chunk without any label hit
    top_k: int = 8          # tags kept per chunk
    wiki_weight: float = 0.7
    top_share: float = 0.1  # rollup: mean of the top 10% of chunk scores
    gamma: float = 0.5      # rollup: a broader concept inherits gamma x its narrower one's score
    doc_top: int = 30       # document tags kept

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:12]


# --- lexical -----------------------------------------------------------------

_WORD_RE = re.compile(r"[A-Za-z0-9]+")


@lru_cache(maxsize=1 << 18)
def _sing(word: str) -> str:
    return singularize(word)


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(unicodedata.normalize("NFKC", text))


def _as_acronym(token: str) -> bool:
    """Written as an acronym: every letter a capital, a plural 's' allowed
    (SOC, PEMFCs, H2, 3D, 5G; not 'soc')."""
    if len(token) > 2 and token.endswith("s"):
        token = token[:-1]
    letters = [ch for ch in token if ch.isalpha()]
    return bool(letters) and all(ch.isupper() for ch in letters)


class Lexicon:
    """Concept labels as word tuples, matched longest first."""

    def __init__(self, labels: list[tuple[str, int, str]]):
        """labels: (label, concept, kind); for a label two concepts share, the first listed wins."""
        self.entries: dict[tuple[str, ...], tuple[int, bool]] = {}
        self.max_len: dict[str, int] = {}
        for label, cid, kind in labels:
            key = tuple(_sing(w.lower()) for w in _words(label))
            if not key or len(key) > MAX_LABEL_WORDS or key in self.entries:
                continue
            if len(key) == 1 and kind != "acronym":
                # "control", "model", "energy": in every text, so their hits carry no
                # information (hold-out: the commonest wrong top-5 tags). Such concepts
                # are still tagged by their profile.
                continue
            self.entries[key] = (cid, kind == "acronym")
            self.max_len[key[0]] = max(self.max_len.get(key[0], 0), len(key))

    def count(self, text: str) -> dict[int, int]:
        raw = _words(text)
        low = [_sing(w.lower()) for w in raw]
        hits: dict[int, int] = {}
        i, n = 0, len(low)
        while i < n:
            longest = self.max_len.get(low[i])
            if longest:
                for k in range(min(longest, n - i), 0, -1):
                    entry = self.entries.get(tuple(low[i:i + k]))
                    if entry and (not entry[1] or _as_acronym(raw[i])):
                        hits[entry[0]] = hits.get(entry[0], 0) + 1
                        i += k
                        break
                else:
                    i += 1
            else:
                i += 1
        return hits


def load_lexicon(conn: sqlite3.Connection) -> Lexicon:
    return Lexicon(conn.execute(
        "SELECT l.label, l.concept_id, l.kind FROM concept_labels l JOIN concepts c USING (concept_id) "
        "WHERE c.status = 'active' ORDER BY c.source = 'article' DESC, l.freq DESC, c.support DESC").fetchall())


# --- vector ------------------------------------------------------------------

class Vectorizer:
    """Chunk text -> cosine with every concept profile."""

    def __init__(self, stems: list[str], idf: np.ndarray, profiles: Profiles):
        self.col = {s: i for i, s in enumerate(stems)}
        self.idf = idf
        m = profiles.matrix.tocsc()
        used = np.flatnonzero(np.diff(m.indptr))          # stems some profile uses
        self.sub = {int(c): j for j, c in enumerate(used)}
        self.profiles_t = m[:, used].T.tocsr()             # used stems x concepts
        self.concept_ids = profiles.concept_ids
        self.column = {c: j for j, c in enumerate(profiles.concept_ids)}

    def cosines(self, texts: list[str]) -> np.ndarray:
        """chunks x concepts."""
        data, rows, cols = [], [], []
        for r, text in enumerate(texts):
            w = {}
            for stem, f in tokenize(text).items():
                c = self.col.get(stem)
                if c is not None:
                    w[c] = (1 + math.log(f)) * float(self.idf[c])
            norm = math.sqrt(sum(v * v for v in w.values()))
            if not norm:
                continue
            for c, v in w.items():
                j = self.sub.get(c)
                if j is not None:
                    rows.append(r)
                    cols.append(j)
                    data.append(v / norm)
        chunks = sp.csr_matrix((data, (rows, cols)), shape=(len(texts), len(self.sub)))
        return (chunks @ self.profiles_t).toarray()


# --- signals and scores --------------------------------------------------------

@dataclass
class ChunkSignals:
    chunk_id: int
    seq: int
    page: int | None
    signals: dict[int, tuple[int, float]] = field(default_factory=dict)   # concept -> (lex, vec)


def signals(lexicon: Lexicon, vectorizer: Vectorizer, texts: list[str],
            chunks: list[tuple[int, int, int | None]]) -> list[ChunkSignals]:
    """Both signals for each chunk ((chunk_id, seq, page) with its text)."""
    cos = vectorizer.cosines(texts)
    ids = vectorizer.concept_ids
    out = []
    for r, ((chunk_id, seq, page), text) in enumerate(zip(chunks, texts)):
        row = cos[r]
        found: dict[int, tuple[int, float]] = {}
        for cid, n in lexicon.count(text).items():
            j = vectorizer.column.get(cid)
            found[cid] = (n, float(row[j]) if j is not None else 0.0)
        # Then the closest profiles, up to MAX_SIGNALS in all (ties by concept id).
        # Independent of the scoring parameters, so the evaluation grid sees the same
        # candidates for every alpha. With ~4,000 concepts, ~1,400 per chunk pass
        # MIN_SIGNAL_VEC: select with numpy instead of building and sorting them all.
        room = MAX_SIGNALS - len(found)
        if room > 0:
            cand = np.flatnonzero(row >= MIN_SIGNAL_VEC)
            if found:
                cand = cand[np.isin(cand, [vectorizer.column[c] for c in found if c in vectorizer.column], invert=True)]
            if len(cand) > room:
                vals = row[cand]
                kth = np.partition(vals, len(vals) - room)[len(vals) - room]       # the room-th largest
                above = cand[vals > kth]
                ties = sorted(cand[vals == kth], key=lambda j: ids[j])[:room - len(above)]
                cand = [*above, *ties]
            for j in cand:
                found[ids[j]] = (0, float(row[j]))
        out.append(ChunkSignals(chunk_id, seq, page, found))
    return out


def score_chunk(sig: ChunkSignals, params: Params, wiki: set[int]) -> list[tuple[int, int, float, float]]:
    """(concept, lex, vec, score) of the chunk's top-k tags."""
    article_strong = any(vec >= params.tau for cid, (_, vec) in sig.signals.items() if cid not in wiki)
    tags = []
    for cid, (lex, vec) in sig.signals.items():
        if lex < 1 and vec < params.tau:
            continue
        s = params.alpha * math.log1p(lex) + params.beta * vec
        if cid in wiki:
            if article_strong:
                continue
            s *= params.wiki_weight
        tags.append((cid, lex, vec, s))
    tags.sort(key=lambda t: (-t[3], t[0]))
    return tags[:params.top_k]


def doc_tags(sigs: list[ChunkSignals], params: Params, wiki: set[int],
             broader: dict[int, list[int]]) -> tuple[list[list[tuple]], list[DocTag]]:
    chunk_tags = [score_chunk(s, params, wiki) for s in sigs]
    per_chunk = [[(cid, score) for cid, _, _, score in tags] for tags in chunk_tags]
    tags = rollup(per_chunk, [(s.seq, s.page) for s in sigs], broader, params.top_share, params.gamma)
    return chunk_tags, tags[:params.doc_top]


# --- workers -----------------------------------------------------------------

_worker: dict = {}


def _init_worker(db_path: str, index_dir: str, profiles: Profiles, lexicon: Lexicon, skip_first_page: bool) -> None:
    directory = Path(index_dir)
    stems = json.loads((directory / "stems.json").read_text(encoding="utf-8"))
    _worker.update(conn=sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True),
                   vectorizer=Vectorizer(stems, np.load(directory / "idf.npy"), profiles),
                   lexicon=lexicon, skip_first_page=skip_first_page)


def doc_chunks(conn: sqlite3.Connection, doc_id: str, skip_first_page: bool = False):
    row = conn.execute("SELECT text FROM doc_text WHERE doc_id = ?", (doc_id,)).fetchone()
    if not row:
        return [], []
    text = row[0]
    chunks, texts = [], []
    for chunk_id, seq, start, end, page in conn.execute(
            "SELECT chunk_id, seq, char_start, char_end, page_start FROM chunks WHERE doc_id = ? ORDER BY seq",
            (doc_id,)):
        if skip_first_page and (page is None or page <= 1):
            continue
        chunks.append((chunk_id, seq, page))
        texts.append(text[start:end])
    return chunks, texts


def _signals_batch(doc_ids: list[str]) -> list[tuple[str, list[ChunkSignals]]]:
    w = _worker
    out = []
    for doc_id in doc_ids:
        chunks, texts = doc_chunks(w["conn"], doc_id, w["skip_first_page"])
        out.append((doc_id, signals(w["lexicon"], w["vectorizer"], texts, chunks) if chunks else []))
    return out


def scan(db_path: Path, index_dir: Path, profiles: Profiles, lexicon: Lexicon, doc_ids: list[str], *,
         jobs: int = 4, batch: int = 20, skip_first_page: bool = False):
    """Yield (doc_id, signals) for every document, in completion order."""
    batches = [doc_ids[i:i + batch] for i in range(0, len(doc_ids), batch)]
    args = (str(db_path), str(index_dir), profiles, lexicon, skip_first_page)
    if jobs <= 1:
        _init_worker(*args)
        try:
            for b in batches:
                yield from _signals_batch(b)
        finally:
            _worker.pop("conn").close()
        return
    # A bounded window of batches in flight: if the writer falls behind, finished
    # signals don't pile up in memory (a full library is 1.27 M chunks).
    pool = ProcessPoolExecutor(jobs, initializer=_init_worker, initargs=args)
    pending, queue = set(), iter(batches)
    try:
        for b in itertools.islice(queue, jobs * IN_FLIGHT_PER_JOB):
            pending.add(pool.submit(_signals_batch, b))
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for f in done:
                for b in itertools.islice(queue, 1):
                    pending.add(pool.submit(_signals_batch, b))
                yield from f.result()
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()


# --- the stage ----------------------------------------------------------------

@dataclass
class TagResult:
    tagged: int = 0
    unchanged: int = 0
    chunk_tags: int = 0
    doc_tags: int = 0


def _fingerprint(conn: sqlite3.Connection, params: Params, profiles: Profiles) -> str:
    """Everything the tags depend on: labels (vocab), idf (vectors), the profiles
    themselves, and the parameters. Not the definitions: re-mining them doesn't retag."""
    return (f"v{TAGGER_VERSION}/{params.fingerprint()}/{db.get_fingerprint(conn, 'vocab')}/"
            f"{db.get_fingerprint(conn, 'vectors')}/{digest(profiles)}")


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


class StaleProfiles(RuntimeError):
    pass


def tag_library(conn: sqlite3.Connection, db_path: Path, index_dir: Path, *, params: Params = Params(),
                force: bool = False, jobs: int = 4, progress=None) -> TagResult:
    from studyapp.vocab.define import profiles_current
    if not profiles_current(conn):
        raise StaleProfiles("the concept profiles predate the vocabulary or the index -- run `studyapp profiles` first")
    check_index_files(index_dir)            # here, not in the workers: an error there is only "BrokenProcessPool"
    result = TagResult()
    # Rows of concepts deleted or rejected since (an owner's 'rejected' Wikipedia concept) are dropped.
    active = {c for (c,) in conn.execute("SELECT concept_id FROM concepts WHERE status = 'active'")}
    profiles = restrict(load_profiles(index_dir), active)
    fp = _fingerprint(conn, params, profiles)
    rows = conn.execute(
        "SELECT d.doc_id, t.text_sha256, d.ingested_at, s.text_sha256 FROM documents d JOIN doc_text t USING (doc_id) "
        "LEFT JOIN stage_state s ON s.doc_id = d.doc_id AND s.stage = ? "
        "WHERE d.text_status = 'ok' ORDER BY d.doc_id", (STAGE,)).fetchall()
    key_of, todo = {}, []       # doc_id -> chunk key (text + ingested_at: chunk ids change on re-extraction)
    for doc_id, sha, ingested_at, done in rows:
        key = db.chunk_key(sha, ingested_at)
        if not force and done == f"{key}/{fp}":
            result.unchanged += 1
        else:
            key_of[doc_id] = key
            todo.append(doc_id)
    if not todo:
        if not conn.execute("SELECT 1 FROM concept_stats LIMIT 1").fetchone():
            update_concept_stats(conn)
        return result
    lexicon = load_lexicon(conn)
    wiki = {c for (c,) in conn.execute("SELECT concept_id FROM concepts WHERE source = 'wikipedia'")} & active
    broader = {child: [p for p in parents if p in active]
               for child, parents in broader_map(conn).items() if child in active}
    authors: dict[str, set[int]] = {}
    for doc_id, cid in conn.execute("SELECT DISTINCT k.doc_id, k.concept_id FROM doc_keywords k "
                                    "JOIN concepts c USING (concept_id) WHERE c.status = 'active'"):
        authors.setdefault(doc_id, set()).add(cid)

    for i, (doc_id, sigs) in enumerate(scan(db_path, index_dir, profiles, lexicon, todo, jobs=jobs), 1):
        chunk_tags, tags = doc_tags(sigs, params, wiki, broader)
        by_cid = {t.concept_id: t for t in tags}
        with conn:
            conn.execute("DELETE FROM chunk_concepts WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE doc_id = ?)",
                         (doc_id,))
            conn.execute("DELETE FROM doc_concepts WHERE doc_id = ?", (doc_id,))
            conn.executemany("INSERT INTO chunk_concepts(chunk_id, concept_id, lex_hits, vec_score, score) "
                             "VALUES (?,?,?,?,?)",
                             [(s.chunk_id, cid, lex, round(vec, 4), round(score, 4))
                              for s, ct in zip(sigs, chunk_tags) for cid, lex, vec, score in ct])
            rows = [(doc_id, t.concept_id, round(t.score, 4), _round(t.coverage), t.n_chunks, t.first_chunk,
                     "inferred") for t in tags]
            for cid in sorted(authors.get(doc_id, ())):
                t = by_cid.get(cid)
                rows.append((doc_id, cid, 1.0, _round(t.coverage) if t else None, t.n_chunks if t else None,
                             t.first_chunk if t else None, "author"))
            conn.executemany("INSERT INTO doc_concepts(doc_id, concept_id, score, coverage, n_chunks, first_chunk, "
                             "origin) VALUES (?,?,?,?,?,?,?)", rows)
            conn.execute("INSERT INTO stage_state(doc_id, stage, text_sha256) VALUES (?,?,?) "
                         "ON CONFLICT(doc_id, stage) DO UPDATE SET text_sha256 = excluded.text_sha256",
                         (doc_id, STAGE, f"{key_of[doc_id]}/{fp}"))
        result.tagged += 1
        result.chunk_tags += sum(len(ct) for ct in chunk_tags)
        result.doc_tags += len(rows)
        if progress and (i % 50 == 0 or i == len(todo)):
            progress(i, len(todo))
    update_concept_stats(conn)
    return result


def update_concept_stats(conn: sqlite3.Connection) -> None:
    """The ranking prior over the whole library (rollup.concept_weights)."""
    tops: dict[str, list[int]] = {}
    for doc_id, cid in conn.execute("SELECT doc_id, concept_id FROM doc_concepts WHERE origin = 'inferred' "
                                    "ORDER BY doc_id, score DESC, concept_id"):
        tops.setdefault(doc_id, []).append(cid)
    weights = concept_weights(tops.values())
    with conn:
        conn.execute("DELETE FROM concept_stats")
        conn.executemany("INSERT INTO concept_stats VALUES (?,?,?)",
                         [(c, df, round(w, 4)) for c, (df, w) in sorted(weights.items())])
