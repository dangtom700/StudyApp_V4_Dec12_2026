import hashlib

import numpy as np
import pytest
import scipy.sparse as sp

from studyapp import db
from studyapp.corpus import vectors
from studyapp.corpus.vectors import build_index, decode_terms, encode_terms, update_terms
from studyapp.use.query import load_index, rank

DOCS = {
    # doc_id: (kind, title, text)
    "a" * 64: ("article", "PEMFC water management",
               "proton exchange membrane fuel cell water management flooding membrane hydration " * 20),
    "b" * 64: ("article", "MPC for HVAC",
               "model predictive control building hvac energy optimization controller " * 20),
    "c" * 64: ("book", "Fuel Cell Handbook",
               "fuel cell stack catalyst membrane electrode hydrogen oxygen cell voltage " * 60),
    "d" * 64: ("book", "Syntax of Dutch",
               "dutch syntax verb clause word order linguistics grammar sentence " * 60),
    "e" * 64: ("book", "Scanned atlas", ""),
}


def _add(conn, doc_id, kind, title, text):
    sha = hashlib.sha256(text.encode()).hexdigest()
    conn.execute(
        "INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
        "VALUES (?,?,?,?, 'pdf', 'now') ON CONFLICT(doc_id) DO UPDATE SET text_status = excluded.text_status",
        (doc_id, kind, title, "ok" if text else "empty"),
    )
    conn.execute(
        "INSERT INTO doc_text(doc_id, text_sha256, text) VALUES (?,?,?) "
        "ON CONFLICT(doc_id) DO UPDATE SET text_sha256 = excluded.text_sha256, text = excluded.text",
        (doc_id, sha, text),
    )
    conn.commit()


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(vectors, "VOCAB_MIN_DF", 1)   # a 4-document corpus
    conn = db.connect(tmp_path / "q.db")
    for doc_id, (kind, title, text) in DOCS.items():
        _add(conn, doc_id, kind, title, text)
    update_terms(conn, jobs=1)
    out = tmp_path / "vectors"
    build_index(conn, out)
    yield conn, out
    conn.close()


def test_terms_roundtrip():
    freq = {"membran": 3, "fuel": 1, "cell": 7}
    assert decode_terms(encode_terms(freq)) == freq


def test_update_terms_is_incremental_and_skips_empty(corpus):
    conn, _ = corpus
    assert conn.execute("SELECT count(*) FROM doc_terms").fetchone()[0] == 4   # 'e' has no text
    assert update_terms(conn, jobs=1) == (0, 4)
    _add(conn, "d" * 64, "book", "Syntax of Dutch", "dutch phonology vowel " * 50)
    assert update_terms(conn, jobs=1) == (1, 3)


def test_index_rows_are_unit_vectors_and_rebuild_is_skipped(corpus):
    conn, out = corpus
    m = sp.load_npz(out / "doc_tfidf.npz")
    assert m.shape[0] == 4
    assert np.allclose(sp.linalg.norm(m, axis=1), 1.0, atol=1e-5)
    assert build_index(conn, out).skipped
    _add(conn, "b" * 64, "article", "MPC for HVAC", "model predictive control robust tube " * 30)
    update_terms(conn, jobs=1)
    assert not build_index(conn, out).skipped


def test_an_interrupted_or_mixed_index_is_refused(corpus):
    import json

    from studyapp.use.query import BUILDING, IndexIncomplete
    conn, out = corpus
    (out / BUILDING).touch()                                     # a build stopped halfway through the swap
    with pytest.raises(IndexIncomplete):
        load_index(out)
    assert not build_index(conn, out).skipped                    # same fingerprint, still rebuilt
    assert not (out / BUILDING).exists() and load_index(out)
    ids = json.loads((out / "doc_ids.json").read_text(encoding="utf-8"))
    (out / "doc_ids.json").write_text(json.dumps(ids[:-1]), encoding="utf-8")   # files from different builds
    with pytest.raises(IndexIncomplete):
        load_index(out)
    assert not list(out.glob("*.tmp"))


def test_truncated_rows_keep_their_full_norm(corpus, monkeypatch):
    conn, out = corpus
    monkeypatch.setattr(vectors, "DOC_MAX_TERMS", 2)
    build_index(conn, out, force=True)
    m = sp.load_npz(out / "doc_tfidf.npz")
    assert m.getnnz(axis=1).max() == 2
    assert (sp.linalg.norm(m, axis=1) < 1.0).all()     # a part of a unit vector


def test_query_ranks_tags_and_explains(corpus):
    conn, out = corpus
    index = load_index(out)
    result = rank(index, conn, "PEM fuel cell membrane water flooding, plus quasar", top=10)
    assert [h.title for h in result.hits[:2]] == ["PEMFC water management", "Fuel Cell Handbook"]
    assert [h.kind for h in result.hits[:2]] == ["article", "book"]
    assert [h.rank for h in result.hits] == list(range(1, len(result.hits) + 1))
    assert all(a.score >= b.score for a, b in zip(result.hits, result.hits[1:]))
    assert "Syntax of Dutch" not in [h.title for h in result.hits]   # shares nothing: score 0
    assert "quasar" in result.ignored
    assert set(result.hits[0].terms) <= {"water", "flood", "membran", "fuel", "cell", "pem"}


def test_query_kind_filter(corpus):
    conn, out = corpus
    result = rank(load_index(out), conn, "fuel cell membrane", kind="book")
    assert [h.kind for h in result.hits] == ["book"] and result.hits[0].title == "Fuel Cell Handbook"


def test_query_year_journal_filters_and_cited_by(corpus):
    conn, out = corpus
    a, b = "a" * 64, "b" * 64
    conn.executemany("INSERT INTO article_meta(doc_id, journal, journal_code, year) VALUES (?,?,?,?)",
                     [(a, "Journal of Power Sources", "jpowsour", 2020), (b, "Energy and Buildings", "enbuild", 2025)])
    conn.execute("UPDATE documents SET doi = '10.1016/j.jpowsour.2020.1' WHERE doc_id = ?", (a,))
    conn.execute("INSERT INTO citations VALUES (?, '10.1016/j.jpowsour.2020.1', 'ref')", (b,))
    index = load_index(out)
    prompt = "fuel cell membrane model predictive control"
    every = rank(index, conn, prompt)
    assert {h.kind for h in every.hits} == {"article", "book"}
    hit_a = next(h for h in every.hits if h.doc_id == a)
    assert (hit_a.journal, hit_a.year, hit_a.cited_by) == ("Journal of Power Sources", 2020, 1)
    assert [h.doc_id for h in rank(index, conn, prompt, year_from=2021).hits] == [b]   # books drop out
    assert [h.doc_id for h in rank(index, conn, prompt, year_to=2020).hits] == [a]
    assert [h.doc_id for h in rank(index, conn, prompt, journal="POWER").hits] == [a]
    assert [h.doc_id for h in rank(index, conn, prompt, journal="enbuild").hits] == [b]
