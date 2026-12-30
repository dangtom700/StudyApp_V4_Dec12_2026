"""Schema, migrations and build_state fingerprints.

Schema follows docs/architecture.md "Schema (core)", with these additions:

- doc_text: the full text each document's chunks point into (char offsets),
  chunk text = doc_text.text[start:end]. For PDF-extracted documents it is the
  pages joined by "\\f"; the 44 books whose text came from V2 (text_source
  'v2', the removed bootstrap fallback) have no page boundaries.
- doc_sources: which V2/V3 corpus such a document's fallback text came from.
- file_names: the original download names (the V2/V3 name maps).
- documents.text_source / file_size / file_mtime_ns / extract_version.

chunks_fts is left to M4: its content mode (contentless vs external content on
doc_text) is a search-layer decision, and nothing before M4 queries it.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 24

SCHEMA_V1 = """
-- L1 Corpus -----------------------------------------------------------------
CREATE TABLE documents (
    doc_id      TEXT PRIMARY KEY,                 -- SHA-256 of the PDF bytes
    kind        TEXT NOT NULL CHECK(kind IN ('book','article')),
    title       TEXT,
    doi         TEXT,
    isbn        TEXT,
    page_count  INTEGER,
    source_path TEXT,                             -- PDF path relative to STUDYAPP_ROOT
    text_status TEXT NOT NULL CHECK(text_status IN ('ok','empty')),
    -- 'pdf': extracted here, page by page. 'v2': the removed V2 fallback, no pages.
    text_source TEXT NOT NULL CHECK(text_source IN ('pdf','v2','v3')),
    file_size       INTEGER,                      -- PDF stamp at extraction: an unchanged
    file_mtime_ns   INTEGER,                      -- file is skipped without being opened
    extract_version INTEGER,
    ingested_at TEXT NOT NULL
);

-- Original download names, keyed by the hash the file was renamed to. Replaces
-- books/_original_names.json and V3 data/article_hashes.json as the record, so
-- they survive V2/V3 being deleted. No FK: a name can precede ingestion.
CREATE TABLE file_names (
    doc_id TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('books','articles')),
    seq    INTEGER NOT NULL,      -- order in the source map; the first is the title
    name   TEXT NOT NULL,
    PRIMARY KEY (doc_id, source, name)
) WITHOUT ROWID;

CREATE TABLE doc_sources (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    corpus TEXT NOT NULL CHECK(corpus IN ('v2','v3')),
    ref    TEXT NOT NULL,          -- V2: raw_text path (relative); V3: file_info.file_id
    PRIMARY KEY (doc_id, corpus)
) WITHOUT ROWID;

CREATE TABLE doc_text (
    doc_id      TEXT PRIMARY KEY REFERENCES documents(doc_id) ON DELETE CASCADE,
    text_sha256 TEXT NOT NULL,     -- change detection: same hash -> nothing to redo
    text        TEXT NOT NULL
);

CREATE TABLE pages (
    doc_id  TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    text    TEXT NOT NULL,
    PRIMARY KEY (doc_id, page_no)
);

CREATE TABLE chunks (
    chunk_id   INTEGER PRIMARY KEY,
    doc_id     TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    char_start INTEGER NOT NULL,
    char_end   INTEGER NOT NULL,
    page_start INTEGER,
    page_end   INTEGER,
    n_tokens   INTEGER NOT NULL,   -- whitespace word count
    UNIQUE (doc_id, seq)
);

-- L2 Vocabulary -------------------------------------------------------------
CREATE TABLE concepts (
    concept_id INTEGER PRIMARY KEY,
    pref_label TEXT NOT NULL,
    source     TEXT NOT NULL CHECK(source IN ('article','wikipedia','manual')),
    support    INTEGER NOT NULL DEFAULT 0,
    status     TEXT NOT NULL CHECK(status IN ('active','candidate','rejected'))
);

CREATE TABLE concept_labels (
    concept_id INTEGER NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    label      TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK(kind IN ('pref','alt','acronym')),
    freq       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (concept_id, label)
);
CREATE INDEX concept_labels_label ON concept_labels(label);

CREATE TABLE concept_relations (
    src    INTEGER NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    dst    INTEGER NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    rel    TEXT NOT NULL CHECK(rel IN ('broader','related')),
    weight REAL,
    PRIMARY KEY (src, dst, rel)
);

CREATE TABLE concept_definitions (
    concept_id  INTEGER NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    text        TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('mined','wikipedia','manual')),
    doc_id      TEXT,
    page_no     INTEGER,
    url         TEXT,
    revid       INTEGER,
    fetched_at  TEXT,
    score       REAL,
    is_primary  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE doc_keywords (
    doc_id      TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    raw_keyword TEXT NOT NULL,
    concept_id  INTEGER REFERENCES concepts(concept_id) ON DELETE SET NULL,
    PRIMARY KEY (doc_id, raw_keyword)
);

-- L3 Indexing ---------------------------------------------------------------
CREATE TABLE chunk_concepts (
    chunk_id   INTEGER NOT NULL REFERENCES chunks(chunk_id) ON DELETE CASCADE,
    concept_id INTEGER NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    lex_hits   INTEGER NOT NULL,
    vec_score  REAL NOT NULL,
    score      REAL NOT NULL,
    PRIMARY KEY (chunk_id, concept_id)
) WITHOUT ROWID;

CREATE TABLE doc_concepts (
    doc_id      TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    concept_id  INTEGER NOT NULL REFERENCES concepts(concept_id) ON DELETE CASCADE,
    score       REAL NOT NULL,
    coverage    REAL,
    n_chunks    INTEGER,
    first_chunk INTEGER,
    origin      TEXT NOT NULL CHECK(origin IN ('author','inferred')),
    PRIMARY KEY (doc_id, concept_id, origin)
) WITHOUT ROWID;

-- Owner data: never rewritten by a rebuild, so no cascades from machine tables.
CREATE TABLE tag_review (
    doc_id     TEXT NOT NULL,
    concept_id INTEGER NOT NULL,
    verdict    TEXT NOT NULL CHECK(verdict IN ('accept','reject')),
    at         TEXT NOT NULL,
    PRIMARY KEY (doc_id, concept_id)
);

CREATE TABLE user_meta (
    doc_id      TEXT PRIMARY KEY,
    read_status TEXT,
    rating      INTEGER,
    notes       TEXT,
    updated_at  TEXT
);

-- Fingerprint of the inputs each stage last completed on (V3 src/db.py pattern),
-- so a run with nothing new can skip the stage.
CREATE TABLE build_state (
    stage       TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL
);
"""

# v2: per-document stem counts for the TF-IDF index (corpus/vectors.py).
SCHEMA_V2 = """
CREATE TABLE doc_terms (
    doc_id      TEXT PRIMARY KEY REFERENCES documents(doc_id) ON DELETE CASCADE,
    text_sha256 TEXT NOT NULL,     -- doc_text hash these counts were computed from
    n_tokens    INTEGER NOT NULL,  -- tokens kept by tokenize(), before vocabulary pruning
    terms       BLOB NOT NULL      -- zlib("stem\\tcount\\n"...)
);
"""

# v3: the file-preparation stages (studyapp/prep/): dedupe, compress, hash.
SCHEMA_V3 = """
-- Content fingerprints for dedupe (V2 dedupe_pdf.py tiers 3-4), from doc_text.
CREATE TABLE doc_fingerprints (
    doc_id      TEXT PRIMARY KEY REFERENCES documents(doc_id) ON DELETE CASCADE,
    text_sha256 TEXT NOT NULL,     -- doc_text hash this was computed from
    canon_sha   TEXT,              -- sha256 of the canonical first 20k words; NULL = too little text
    n_chars     INTEGER NOT NULL,  -- length of that canonical text (fuzzy-tier length band)
    sketch      BLOB               -- bottom-k shingle sketch, built with the fingerprint
);
CREATE INDEX doc_fingerprints_canon ON doc_fingerprints(canon_sha);

-- Every Ghostscript run (V2 compression_log.csv / V3 article_compression_log.csv,
-- imported). A file whose size still equals its last out_bytes is never
-- compressed again: each pass re-downsamples images, and that loss is permanent.
CREATE TABLE compression_log (
    at        TEXT NOT NULL,
    file      TEXT NOT NULL,       -- file name in its folder at the time
    status    TEXT NOT NULL,       -- compressed | kept-original | gs-failed | verify-failed | ...
    in_bytes  INTEGER NOT NULL,
    out_bytes INTEGER NOT NULL,
    preset    TEXT,
    pages     INTEGER
);
CREATE INDEX compression_log_file ON compression_log(file);

CREATE TABLE dedupe_log (
    at        TEXT NOT NULL,
    action    TEXT NOT NULL,       -- quarantined | deleted | would-quarantine | ...
    incoming  TEXT NOT NULL,       -- the duplicate's file name
    keeper    TEXT NOT NULL,       -- doc_id (or incoming name) of the copy kept
    tier      TEXT NOT NULL,       -- sha256 | filename | doi | text-hash | text-fuzzy | incoming-twin
    score     REAL NOT NULL
);

CREATE TABLE rename_log (
    at       TEXT NOT NULL,
    folder   TEXT NOT NULL,        -- relative to STUDYAPP_ROOT, or absolute off-root
    old_name TEXT NOT NULL,
    new_name TEXT NOT NULL,
    sha256   TEXT NOT NULL,
    reason   TEXT NOT NULL         -- rename | duplicate
);
"""

# v4: features beyond V2/V3 -- article metadata, citations (studyapp enrich).
SCHEMA_V4 = """
-- Which doc_text version a per-document stage last processed (incremental marker).
CREATE TABLE stage_state (
    doc_id      TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    stage       TEXT NOT NULL,     -- meta | citations
    text_sha256 TEXT NOT NULL,
    PRIMARY KEY (doc_id, stage)
);

-- Parsed from an article's first page (Elsevier layout; partial elsewhere).
CREATE TABLE article_meta (
    doc_id       TEXT PRIMARY KEY REFERENCES documents(doc_id) ON DELETE CASCADE,
    journal      TEXT,
    journal_code TEXT,             -- from the DOI: 10.1016/j.<code>.YYYY...
    year         INTEGER,
    received     TEXT,             -- ISO dates
    accepted     TEXT,
    abstract     TEXT
);

-- DOIs a document's text cites. Resolved to library documents at query time
-- (lower(documents.doi) = cited_doi), so a newly added paper links up by itself.
CREATE TABLE citations (
    src_doc   TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    cited_doi TEXT NOT NULL,       -- cleaned, lowercase
    ref_text  TEXT,                -- the citing reference, <= 300 chars (offline label)
    PRIMARY KEY (src_doc, cited_doi)
);
CREATE INDEX citations_doi ON citations(cited_doi);
CREATE INDEX documents_doi_lower ON documents(lower(doi));
"""

# v5: titles for documents with no recorded download name (studyapp titles).
SCHEMA_V5 = """
CREATE TABLE derived_titles (
    doc_id TEXT PRIMARY KEY REFERENCES documents(doc_id) ON DELETE CASCADE,
    title  TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('pdf-metadata', 'first-page'))
);
"""

# v6: M1 vocabulary -- acronym definitions found in article text (studyapp vocab).
SCHEMA_V6 = """
CREATE TABLE acronym_pairs (
    short     TEXT NOT NULL,       -- acronym key: 'pemfc'
    long_key  TEXT NOT NULL,       -- normalized expansion: 'proton exchange membrane fuel cell'
    long_form TEXT NOT NULL,       -- its commonest spelling in the text
    n_docs    INTEGER NOT NULL,    -- articles defining it
    PRIMARY KEY (short, long_key)
);
"""

# v7: M2 -- Wikipedia lead paragraphs, cached per requested title so a
# definition rebuild never asks Wikipedia twice (studyapp define).
SCHEMA_V7 = """
CREATE TABLE wiki_pages (
    query          TEXT PRIMARY KEY,   -- the title asked for, lowercased
    title          TEXT,               -- after redirects; NULL when there is no such page
    pageid         INTEGER,
    revid          INTEGER,
    url            TEXT,
    extract        TEXT,               -- lead section, plain text
    disambiguation INTEGER NOT NULL DEFAULT 0,
    fetched_at     TEXT NOT NULL
);
CREATE INDEX concept_definitions_concept ON concept_definitions(concept_id);
"""

# v8: M3 -- "documents tagged with this concept", best first (review queue, concept pages).
SCHEMA_V8 = """
CREATE INDEX doc_concepts_concept ON doc_concepts(concept_id, score);
"""

# v9: M3 -- the concept prior: how many documents have a concept in their top 10,
# and the ranking weight that follows (index/rollup.py concept_weights).
SCHEMA_V9 = """
CREATE TABLE concept_stats (
    concept_id INTEGER PRIMARY KEY REFERENCES concepts(concept_id) ON DELETE CASCADE,
    n_docs     INTEGER NOT NULL,
    weight     REAL NOT NULL
);
"""

# v10: M4 full-text search over chunk text (studyapp fts). Contentless: the text
# stays in doc_text (chunk = substr by char offsets), the index holds only
# postings, rowid = chunk_id. contentless_delete lets a re-indexed or removed
# document's rows be deleted.
SCHEMA_V10 = """
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    text, content='', contentless_delete=1, tokenize='porter unicode61 remove_diacritics 2'
);
"""

# v11: per-document markers of stages built on chunk ids (fts, tags) also
# record documents.ingested_at (db.chunk_key): re-extraction rewrites a
# document's chunks with new ids even when its text is unchanged. Markers
# written before v11 are stamped with the current ingested_at, i.e. taken as
# built on the current chunks: true for this library, where nothing was
# re-extracted after `tag` and `fts` last ran (2026-12-05).
SCHEMA_V11 = """
UPDATE stage_state
SET text_sha256 = substr(text_sha256, 1, 64) || '@' ||
                  (SELECT d.ingested_at FROM documents d WHERE d.doc_id = stage_state.doc_id) ||
                  substr(text_sha256, 65)
WHERE stage IN ('fts', 'tags') AND instr(text_sha256, '@') = 0;
"""

# v12: V2's Wikipedia topic texts live in the database (imported once from
# legacy/wiki_topics by `studyapp import-legacy` or `define`), so `define`
# no longer depends on a folder that can be deleted. And the concept id
# high-water mark: ids are never reused (tag_review and vault notes refer to
# them), so new ones start above every id ever issued, not above the current max.
SCHEMA_V12 = """
CREATE TABLE wiki_topics (
    title TEXT PRIMARY KEY,         -- from the file name: 'abnormal psychology'
    text  TEXT NOT NULL
);
INSERT INTO build_state(stage, fingerprint)
SELECT 'concept_id_high', CAST(max(concept_id) AS TEXT) FROM concepts HAVING count(*) > 0;
"""

# v13: V2's hand-picked fuel-cell and control books (the ground truth of
# `eval --books`), imported from legacy/fuel-cell-books-hash-to-title.tsv by
# `studyapp import-legacy`. category and fc_signal are V2's keyword counts.
SCHEMA_V13 = """
CREATE TABLE fuel_cell_books (
    doc_id    TEXT PRIMARY KEY,     -- no FK: a book may not be in the library
    category  TEXT NOT NULL,        -- 'fuel-cell + control', 'control', ...
    fc_signal INTEGER,
    title     TEXT
);
"""

# v14: stored recommendations (`studyapp related`, index/related.py). Each
# document's best candidates per kind, above a score floor, so `recommend` and
# `export --related` read rows instead of scoring the library on demand.
# Documents are numbered (related_docs) to keep the ~1 M rows small: two
# 64-character doc_ids per row would make the table about five times bigger.
SCHEMA_V14 = """
CREATE TABLE related_docs (
    num    INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused, stable across rebuilds
    doc_id TEXT NOT NULL UNIQUE REFERENCES documents(doc_id) ON DELETE CASCADE
);
CREATE TABLE doc_related (
    seed      INTEGER NOT NULL,          -- related_docs.num of the document recommended from
    other     INTEGER NOT NULL,          -- related_docs.num of the candidate
    score     REAL NOT NULL,             -- library-only blend; ratings and read status apply when reading
    text_cos  REAL NOT NULL,
    concepts  REAL NOT NULL,             -- weighted share of the seed's concepts the candidate has
    cites     INTEGER NOT NULL,          -- bit 1: the seed cites it; bit 2: it cites the seed
    near_copy INTEGER NOT NULL DEFAULT 0,   -- text_cos >= 0.98: a possible duplicate, never recommended
    PRIMARY KEY (seed, other)
) WITHOUT ROWID;
"""

# v15: prompt reading lists (`studyapp prompts`, use/prompts.py). The owner's
# judgements of listed documents (ticks in the vault's results notes, or a
# curated list imported once) are owner data: never rewritten by a rebuild,
# applied when reading, and the test set for tuning the prompt ranker. The
# V2/V3 results for the same prompts are kept as the baseline to compare with.
SCHEMA_V15 = """
CREATE TABLE prompt_judgments (
    prompt  TEXT NOT NULL,             -- prompt key: the prompt note's file stem
    doc_id  TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK(verdict IN ('relevant','irrelevant')),
    source  TEXT NOT NULL CHECK(source IN ('owner','curated')),
    at      TEXT NOT NULL,
    PRIMARY KEY (prompt, doc_id)
) WITHOUT ROWID;
CREATE TABLE prompt_baseline (
    prompt TEXT NOT NULL,
    engine TEXT NOT NULL CHECK(engine IN ('v2','v3')),   -- v2: books, v3: articles
    rank   INTEGER NOT NULL,
    doc_id TEXT NOT NULL,
    score  REAL,
    PRIMARY KEY (prompt, engine, rank)
) WITHOUT ROWID;
"""

# v16: Crossref records of the papers the library cites but doesn't have
# (`studyapp crossref`, corpus/crossref.py), cached so a DOI is asked once: the
# acquisition list's titles, venues and authors. found = 0: Crossref has no such DOI.
SCHEMA_V16 = """
CREATE TABLE crossref_works (
    doi        TEXT PRIMARY KEY,       -- lowercase, as in citations.cited_doi
    found      INTEGER NOT NULL,
    title      TEXT,
    container  TEXT,                   -- journal, book series or proceedings
    year       INTEGER,
    type       TEXT,                   -- journal-article | book | book-chapter | proceedings-article | ...
    authors    TEXT,                   -- JSON list of "Family, Given" (or an organisation's name)
    cited_by   INTEGER,                -- Crossref's is-referenced-by-count, when fetched
    fetched_at TEXT NOT NULL
) WITHOUT ROWID;
"""

# Owner data: the concepts the owner ticked in the reading queue note
# (use/queue.py): known, or not interested. Never rewritten by a rebuild, and no
# cascade: a concept id is never reused, so a row outliving its concept is inert.
SCHEMA_V17 = """
CREATE TABLE concept_knowledge (
    concept_id INTEGER PRIMARY KEY,
    verdict    TEXT NOT NULL CHECK (verdict IN ('known', 'skip')),
    at         TEXT NOT NULL
);
"""

# v18: DOIs not found on page 1: learned from a Crossref title match, or set by the
# owner (corpus/doi_match.py). Owner rows are owner data: never rewritten by a rebuild.
# documents.doi holds the effective DOI (owner > page 1 > Crossref title), so every
# reader of documents.doi sees these. No FK, like concept_knowledge.
SCHEMA_V18 = """
CREATE TABLE doc_doi (
    doc_id   TEXT PRIMARY KEY,
    doi      TEXT,              -- lowercase; NULL only for owner rows: "this document has no DOI"
    source   TEXT NOT NULL CHECK (source IN ('crossref-title', 'owner')),
    evidence TEXT,              -- crossref-title: the Crossref title matched
    at       TEXT NOT NULL,
    CHECK (doi IS NOT NULL OR source = 'owner')
);
"""

# v19: retracted papers kept out of the library (prep/retraction.py). retraction_checks
# caches Crossref's answer per DOI (library, incoming and cited DOIs). retractions
# records what was kept out (an incoming file refused, or a library document removed),
# so a re-download of the same name, bytes or DOI is refused even offline. No FK: the
# document is gone, and its doc_id is never reused.
SCHEMA_V19 = """
CREATE TABLE retraction_checks (
    doi        TEXT PRIMARY KEY,       -- lowercase
    retracted  INTEGER NOT NULL,       -- 1: an update of type retraction | withdrawal | removal
    type       TEXT,                   -- that update's type
    notice_doi TEXT,                   -- the notice's DOI (may be the DOI itself, as Elsevier does)
    source     TEXT,                   -- publisher | retraction-watch
    title      TEXT,                   -- Crossref's title: a library document is removed only when its own agrees
    checked_at TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE retractions (
    at      TEXT NOT NULL,
    doc_id  TEXT,                      -- sha256 of the file (the library doc_id when removed from it)
    name    TEXT,                      -- a download name
    doi     TEXT,                      -- lowercase
    corpus  TEXT NOT NULL CHECK (corpus IN ('articles', 'books')),
    reason  TEXT NOT NULL,             -- name | title | stamp | crossref | known
    action  TEXT NOT NULL              -- refused (incoming file deleted) | removed (from the library)
);
CREATE INDEX retractions_doi ON retractions(doi);
CREATE INDEX retractions_name ON retractions(name);
CREATE INDEX retractions_doc ON retractions(doc_id);
"""

# v20: whether a cited DOI Crossref doesn't know exists at all (doi.org's handle
# API, corpus/crossref.py). A DOI cut short in a reference list (`10.1007/978-3`)
# exists nowhere and pools the citations of many different works; one Crossref
# doesn't hold may still be real (DataCite: arXiv, EU reports, data sets).
SCHEMA_V20 = """
CREATE TABLE doi_registry (
    doi        TEXT PRIMARY KEY,       -- lowercase
    registered INTEGER NOT NULL,       -- 1: doi.org knows it; 0: it exists nowhere
    checked_at TEXT NOT NULL
) WITHOUT ROWID;
"""

# v21: titles the owner set (`meta --title`): a download name cut short, mistyped or
# wrong. Owner data: never rewritten by a rebuild; names.titles() puts them first, so
# refresh_titles() and re-extraction keep them. No FK, like doc_doi.
SCHEMA_V21 = """
CREATE TABLE doc_title (
    doc_id TEXT PRIMARY KEY,
    title  TEXT NOT NULL,
    at     TEXT NOT NULL
) WITHOUT ROWID;
"""

# v22: Crossref's subtitle, kept apart from the title ('Additive Manufacturing
# Technologies' + '3D Printing, Rapid Prototyping, ...'). NULL: never asked for (cached
# before v22: `crossref` asks again, once); '': asked, none.
SCHEMA_V22 = """
ALTER TABLE crossref_works ADD COLUMN subtitle TEXT;
"""

# v23: the SHA-256 a compressed file had as downloaded. Its doc_id is the hash of the
# compressed bytes, so without this a second download of it matches nothing exactly.
# `file` is its name in the folder, re-keyed by `hash` like compression_log's.
SCHEMA_V23 = """
CREATE TABLE original_files (
    sha256 TEXT PRIMARY KEY,
    file   TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX original_files_file ON original_files(file);
CREATE INDEX compression_log_in_bytes ON compression_log(in_bytes);
"""

# v24: evidence for a question (`studyapp synth`, studyapp/synth/). synth_claims is the
# provenance table: every quote in a synthesis note is the document's own text at
# char_start..char_end, replaced on each run of its question. The other two are owner
# data (ticks in the note), never rewritten by a rebuild, no FK: a quote is known by
# the hash of its words, so a verdict survives re-extraction of the document.
SCHEMA_V24 = """
CREATE TABLE synth_questions (
    question_key TEXT PRIMARY KEY,
    question     TEXT NOT NULL,
    about        TEXT,
    also         TEXT,
    built_at     TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE synth_claims (
    question_key TEXT NOT NULL REFERENCES synth_questions(question_key) ON DELETE CASCADE,
    n            INTEGER NOT NULL,
    doc_id       TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    page         INTEGER,                -- NULL when the text has no pages
    char_start   INTEGER NOT NULL,       -- into doc_text.text
    char_end     INTEGER NOT NULL,
    quote_hash   TEXT NOT NULL,
    text         TEXT NOT NULL,          -- the span, whitespace collapsed
    theme        TEXT,
    PRIMARY KEY (question_key, n)
) WITHOUT ROWID;
CREATE INDEX synth_claims_doc ON synth_claims(doc_id);
CREATE TABLE synth_judgments (
    question_key TEXT NOT NULL,
    quote_hash   TEXT NOT NULL,
    doc_id       TEXT NOT NULL,
    text         TEXT NOT NULL,
    verdict      TEXT NOT NULL CHECK (verdict IN ('keep', 'drop')),
    at           TEXT NOT NULL,
    PRIMARY KEY (question_key, quote_hash)
) WITHOUT ROWID;
CREATE TABLE idea_review (
    a       INTEGER NOT NULL,            -- concept ids, a < b
    b       INTEGER NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('keep', 'drop')),
    at      TEXT NOT NULL,
    PRIMARY KEY (a, b),
    CHECK (a < b)
) WITHOUT ROWID;
"""

# MIGRATIONS[n] upgrades a database at user_version n to n + 1.
MIGRATIONS: list[str] = [SCHEMA_V1, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4, SCHEMA_V5, SCHEMA_V6, SCHEMA_V7, SCHEMA_V8, SCHEMA_V9, SCHEMA_V10, SCHEMA_V11,
                         SCHEMA_V12, SCHEMA_V13, SCHEMA_V14, SCHEMA_V15, SCHEMA_V16, SCHEMA_V17, SCHEMA_V18, SCHEMA_V19,
                         SCHEMA_V20, SCHEMA_V21, SCHEMA_V22, SCHEMA_V23, SCHEMA_V24]
assert len(MIGRATIONS) == SCHEMA_VERSION


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) V4's database and bring its schema up to date."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    # Generous timeout: a long ingest and another stage may share the file (WAL
    # allows one writer at a time; each commits in small batches).
    conn = sqlite3.connect(db_path, timeout=120)
    conn.execute("PRAGMA foreign_keys = ON")
    if str(db_path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for target in range(version, SCHEMA_VERSION):
        with conn:
            conn.executescript(MIGRATIONS[target])
            conn.execute(f"PRAGMA user_version = {target + 1}")


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open a database without any chance of writing to it (checks, reports)."""
    return sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)


def chunk_key(text_sha256: str, ingested_at: str) -> str:
    """What a stage built on a document's chunks depends on: its text and its
    chunk ids. Ingest rewrites the chunks (new ids) on every re-extraction,
    even of unchanged text, and stamps ingested_at when it does."""
    return f"{text_sha256}@{ingested_at}"


def get_fingerprint(conn: sqlite3.Connection, stage: str) -> str | None:
    row = conn.execute("SELECT fingerprint FROM build_state WHERE stage = ?", (stage,)).fetchone()
    return row[0] if row else None


def set_fingerprint(conn: sqlite3.Connection, stage: str, fingerprint: str) -> None:
    conn.execute(
        "INSERT INTO build_state(stage, fingerprint) VALUES (?, ?) "
        "ON CONFLICT(stage) DO UPDATE SET fingerprint = excluded.fingerprint",
        (stage, fingerprint),
    )


CONCEPT_ID_HIGH = "concept_id_high"


def new_concept_ids(conn: sqlite3.Connection, n: int) -> list[int]:
    """`n` concept ids never issued before. A deleted concept's id is not
    reused: tag_review verdicts and vault notes refer to ids, and would
    otherwise attach to whatever concept got the id next. Runs inside the
    caller's transaction, so the mark rolls back with the concepts."""
    top = conn.execute("SELECT max(concept_id) FROM concepts").fetchone()[0] or 0
    start = max(top, int(get_fingerprint(conn, CONCEPT_ID_HIGH) or 0)) + 1
    if n > 0:
        set_fingerprint(conn, CONCEPT_ID_HIGH, str(start + n - 1))
    return list(range(start, start + n))
