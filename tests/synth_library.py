"""A small library for the synth tests: documents with text, pages, chunks, tags and both search indexes."""
import hashlib

from studyapp.corpus.fts import build_fts
from studyapp.corpus.vectors import build_index, update_terms

MPC, NMPC, DEGR, FC, BATTERY, RL, FATIGUE = range(1, 8)
LABELS = {MPC: "model predictive control", NMPC: "nonlinear model predictive control", DEGR: "degradation modeling",
          FC: "fuel cell", BATTERY: "battery storage", RL: "reinforcement learning", FATIGUE: "fatigue load"}
FILLER = ("The apparatus was described in detail by the manufacturer and installed in a laboratory room. " * 6).strip()


def doc_id(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def add_doc(conn, name, pages, *, kind="article", abstract=None, keywords=(), year=2025, doi=None):
    """`pages`: one string per page; each page becomes a chunk."""
    d, text = doc_id(name), "\f".join(pages)
    conn.execute("INSERT INTO documents(doc_id, kind, title, doi, page_count, text_status, text_source, ingested_at) "
                 "VALUES (?, ?, ?, ?, ?, 'ok', 'pdf', 'now')", (d, kind, name, doi, len(pages)))
    conn.execute("INSERT INTO doc_text(doc_id, text_sha256, text) VALUES (?, ?, ?)",
                 (d, hashlib.sha256(text.encode()).hexdigest(), text))
    pos = 0
    for i, page in enumerate(pages):
        conn.execute("INSERT INTO chunks(doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", (d, i, pos, pos + len(page), i + 1, i + 1, len(page.split())))
        pos += len(page) + 1
    if kind == "article":
        conn.execute("INSERT INTO article_meta(doc_id, journal, year, accepted, abstract) VALUES (?, 'J. Test', ?, ?, ?)",
                     (d, year, f"{year}-03-01", abstract or pages[0]))
    for c in keywords:
        conn.execute("INSERT INTO doc_keywords VALUES (?, ?, ?)", (d, LABELS[c], c))
        conn.execute("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 1, 1, 'author')", (d, c))
    conn.commit()
    return d


def add_concepts(conn):
    conn.executemany("INSERT INTO concepts VALUES (?, ?, 'article', 5, 'active')", LABELS.items())
    conn.executemany("INSERT INTO concept_labels VALUES (?, ?, 'pref', 5)", LABELS.items())
    conn.execute("INSERT INTO concept_labels VALUES (?, 'mpc', 'acronym', 3)", (MPC,))
    conn.execute("INSERT INTO concept_relations VALUES (?, ?, 'broader', 1.0)", (NMPC, MPC))
    conn.commit()


def build(conn, out):
    update_terms(conn, jobs=1)
    build_index(conn, out)
    build_fts(conn)
