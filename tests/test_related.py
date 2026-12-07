"""Stored recommendation candidates (index/related.py) and reading them (use/recommend.py)."""
import numpy as np
import pytest
import scipy.sparse as sp

from studyapp.index.related import (CITED_BY, CITES_IT, DUPLICATE_COS, W_CITES, W_CONCEPTS, W_TEXT,
                                    build_related, is_current)
from studyapp.use.query import Index
from studyapp.use.recommend import NoRecommendations, _seed_concepts, recommend

N_BOOKS, N_ARTICLES, N_CONCEPTS = 8, 8, 6


def _id(i: int) -> str:
    return f"{i:064x}"


def _add_doc(conn, i: int, kind: str) -> None:
    conn.execute("INSERT INTO documents(doc_id, kind, title, doi, text_status, text_source, ingested_at) "
                 "VALUES (?, ?, ?, ?, 'ok', 'pdf', 'now')", (_id(i), kind, f"{kind} {i}", f"10.1/X.{i}"))


def _index(vectors: dict[str, np.ndarray]) -> Index:
    ids = list(vectors)
    m = np.array([vectors[d] for d in ids], dtype=float)
    m /= np.linalg.norm(m, axis=1, keepdims=True)
    dims = m.shape[1]
    return Index(sp.csr_matrix(m), np.ones(dims), [f"s{i}" for i in range(dims)], {f"s{i}": i for i in range(dims)}, ids)


@pytest.fixture
def lib(v4):
    """16 documents with random text, tags and citations; document 1 is a
    near-copy of document 0."""
    rng = np.random.default_rng(7)
    n = N_BOOKS + N_ARTICLES
    for i in range(n):
        _add_doc(v4, i, "book" if i < N_BOOKS else "article")
    v4.executemany("INSERT INTO concepts VALUES (?, ?, 'article', 1, 'active')",
                   [(c, f"concept {c}") for c in range(1, N_CONCEPTS + 1)])
    v4.executemany("INSERT INTO concept_stats VALUES (?, 1, ?)",
                   [(c, float(rng.uniform(0.5, 3.0))) for c in range(1, N_CONCEPTS + 1)])
    for i in range(n):
        for c in rng.choice(np.arange(1, N_CONCEPTS + 1), size=int(rng.integers(1, 4)), replace=False):
            v4.execute("INSERT INTO doc_concepts VALUES (?, ?, ?, 0.5, 1, 0, 'inferred')",
                       (_id(i), int(c), float(rng.uniform(0.2, 3.0))))
    v4.execute("INSERT INTO doc_concepts VALUES (?, 1, 1.0, NULL, NULL, NULL, 'author')", (_id(N_BOOKS),))
    v4.execute("DELETE FROM doc_concepts WHERE doc_id = ? AND concept_id = 2", (_id(2),))
    v4.execute("INSERT INTO doc_concepts VALUES (?, 2, 9.0, NULL, 0, NULL, 'inferred')", (_id(2),))   # inherited: ignored
    for a, b in [(N_BOOKS, N_BOOKS + 1), (N_BOOKS + 2, 3), (4, N_BOOKS + 2), (N_BOOKS + 1, N_BOOKS)]:
        v4.execute("INSERT INTO citations VALUES (?, ?, NULL)", (_id(a), f"10.1/x.{b}"))
    v4.commit()
    vectors = {_id(i): rng.random(10) ** 3 for i in range(n)}
    vectors[_id(1)] = vectors[_id(0)] + 0.001
    return v4, _index(vectors)


def _stored(conn) -> dict[tuple[str, str], tuple]:
    return {(a, b): rest for a, b, *rest in conn.execute(
        "SELECT s.doc_id, o.doc_id, r.score, r.text_cos, r.concepts, r.cites, r.near_copy FROM doc_related r "
        "JOIN related_docs s ON s.num = r.seed JOIN related_docs o ON o.num = r.other")}


def _reference(conn, index: Index) -> dict[tuple[str, str], float]:
    """Every pair's score, one seed at a time, the way `recommend` used to
    compute it (normalised over every document, not the filtered ones)."""
    dense = index.matrix.toarray()
    cos = dense @ dense.T
    row = {d: i for i, d in enumerate(index.doc_ids)}
    has: dict[str, set[int]] = {}
    for d, c in conn.execute("SELECT doc_id, concept_id FROM doc_concepts t WHERE (origin = 'author' OR n_chunks > 0) "
                             "AND NOT EXISTS (SELECT 1 FROM tag_review r WHERE r.doc_id = t.doc_id "
                             "AND r.concept_id = t.concept_id AND r.verdict = 'reject')"):
        has.setdefault(d, set()).add(c)
    cites = {(a, b) for a, b in conn.execute("SELECT c.src_doc, d.doc_id FROM citations c "
                                             "JOIN documents d ON lower(d.doi) = c.cited_doi")}
    out = {}
    for s in index.doc_ids:
        seed = _seed_concepts(conn, s)
        total = sum(w for _, w in seed.values()) or 1.0
        sims = {o: cos[row[s], row[o]] for o in index.doc_ids if o != s}
        tmax = max((c for c in sims.values() if c < DUPLICATE_COS), default=0.0) or 1.0
        for o, c in sims.items():
            share = sum(w for cid, (_, w) in seed.items() if cid in has.get(o, ())) / total
            linked = (s, o) in cites or (o, s) in cites
            out[s, o] = W_TEXT * c / tmax + W_CONCEPTS * share + W_CITES * linked
    return out


def test_stored_candidates_match_the_per_seed_formula_and_limits(lib):
    conn, index = lib
    r = build_related(conn, index, min_score=0.3, max_per_kind=3, block=5)     # blocks cut across kinds
    assert r.seeds == N_BOOKS + N_ARTICLES and not r.skipped
    stored = _stored(conn)
    ref = _reference(conn, index)
    kind = dict(conn.execute("SELECT doc_id, kind FROM documents"))
    copies = {(_id(0), _id(1)), (_id(1), _id(0))}
    for s in index.doc_ids:
        for k in ("book", "article"):
            want = sorted((o for o in index.doc_ids if o != s and kind[o] == k and ref[s, o] >= 0.3
                           and (s, o) not in copies), key=lambda o: -ref[s, o])[:3]
            got = {o for (a, o), v in stored.items() if a == s and kind[o] == k and not v[4]}
            assert got == set(want), (s, k)
            for o in want:
                assert stored[s, o][0] == pytest.approx(ref[s, o], rel=1e-5)
    near = {pair for pair, v in stored.items() if v[4]}
    assert near == copies                                                       # listed apart, both ways
    bits = {pair: v[3] for pair, v in stored.items() if v[3]}
    assert all(b in (CITES_IT, CITED_BY, CITES_IT | CITED_BY) for b in bits.values())
    if (_id(N_BOOKS), _id(N_BOOKS + 1)) in bits:                                # cite each other
        assert bits[_id(N_BOOKS), _id(N_BOOKS + 1)] == CITES_IT | CITED_BY


def test_rebuilds_only_when_an_input_changes_and_numbers_are_stable(lib):
    conn, index = lib
    build_related(conn, index)
    nums = dict(conn.execute("SELECT doc_id, num FROM related_docs"))
    assert build_related(conn, index).skipped and is_current(conn)

    conn.execute("INSERT INTO tag_review VALUES (?, ?, 'reject', 'now')", (_id(3), 1))
    conn.commit()
    assert not is_current(conn)
    assert not build_related(conn, index).skipped                              # a rejection changes the seed's concepts
    conn.execute("INSERT INTO stage_state VALUES (?, 'tags', 'x')", (_id(5),))
    conn.commit()
    assert not build_related(conn, index).skipped                              # retagged

    gone = _id(N_BOOKS + N_ARTICLES - 1)
    conn.execute("DELETE FROM documents WHERE doc_id = ?", (gone,))
    _add_doc(conn, 99, "article")
    conn.commit()
    index = _index({d: np.eye(10)[i % 10] + 0.1 for i, d in enumerate([*nums, _id(99)]) if d != gone})
    build_related(conn, index)
    after = dict(conn.execute("SELECT doc_id, num FROM related_docs"))
    assert gone not in after and all(after[d] == n for d, n in nums.items() if d != gone)
    assert after[_id(99)] > max(nums.values())                                 # a deleted number is never reused
    assert not conn.execute("SELECT 1 FROM doc_related WHERE seed = ? OR other = ?", (nums[gone], nums[gone])).fetchone()


def test_recommend_reads_filters_and_rates(lib):
    conn, index = lib
    with pytest.raises(NoRecommendations):
        recommend(conn, _id(2))                                                 # never built
    build_related(conn, index, min_score=0.0)
    seed = _id(2)
    r = recommend(conn, seed, top=50)
    assert not r.stale and r.recs
    assert len({x.doc_id for x in r.recs}) == len(r.recs) and seed not in [x.doc_id for x in r.recs]
    assert {x.kind for x in recommend(conn, seed, top=50, kind="article").recs} == {"article"}
    assert [d for d, _, _ in recommend(conn, _id(0)).duplicates] == [_id(1)]
    assert _id(1) not in [x.doc_id for x in recommend(conn, _id(0), top=50).recs]

    last = r.recs[-1].doc_id
    conn.execute("INSERT INTO user_meta(doc_id, rating) VALUES (?, 5)", (last,))
    first = r.recs[0].doc_id
    conn.execute("INSERT INTO user_meta(doc_id, read_status) VALUES (?, 'read')", (first,))
    conn.commit()
    rated = {x.doc_id: x.score for x in recommend(conn, seed, top=50).recs}
    assert first not in rated and rated[last] == pytest.approx(r.recs[-1].score * 1.2)
    assert first in [x.doc_id for x in recommend(conn, seed, top=50, include_read=True).recs]

    _add_doc(conn, 77, "book")                                                  # added since the build
    conn.commit()
    assert recommend(conn, seed).stale
    with pytest.raises(NoRecommendations):
        recommend(conn, _id(77))


def test_mmr_uses_stored_pair_similarity(v4):
    for i, kind in enumerate(["book", "book", "book", "book"]):
        _add_doc(v4, i, kind)
    v4.commit()
    # 1 and 2 are close to each other (cos 0.97) and to 0; 3 is a little further from 0 but unlike them
    index = _index({_id(0): np.array([1.0, 1.0, 0.0, 0.0]), _id(1): np.array([1.0, 0.3, 0.5, 0.0]),
                    _id(2): np.array([1.0, 0.5, 0.6, 0.2]), _id(3): np.array([0.2, 1.0, 0.0, 0.5])})
    build_related(v4, index, min_score=0.0)
    plain = sorted(((o, s) for o, s in v4.execute(
        "SELECT o.doc_id, r.score FROM doc_related r JOIN related_docs o ON o.num = r.other "
        "WHERE r.seed = (SELECT num FROM related_docs WHERE doc_id = ?) AND r.near_copy = 0", (_id(0),))),
        key=lambda x: -x[1])
    assert [o for o, _ in plain] == [_id(2), _id(1), _id(3)]
    assert [x.doc_id for x in recommend(v4, _id(0), top=3).recs] == [_id(2), _id(3), _id(1)]

