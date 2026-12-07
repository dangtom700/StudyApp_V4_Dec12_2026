import hashlib
import math

import pytest

from studyapp.index.evaluate import HoldOut, evaluate
from studyapp.index.review import review_queue, set_verdict, tags_of
from studyapp.index.rollup import rollup, top_mean
from studyapp.index.tagger import ChunkSignals, Lexicon, Params, score_chunk, tag_library
from studyapp.vocab.build import build_vocab, find_concept


def test_lexicon_longest_match_plurals_and_acronym_case():
    lex = Lexicon([("fuel cell", 1, "pref"), ("proton exchange membrane fuel cell", 2, "pref"),
                   ("pemfc", 2, "acronym"), ("soc", 3, "acronym"), ("state of charge", 3, "pref"),
                   ("h2", 4, "acronym")])
    text = ("Proton exchange membrane fuel cells (PEMFCs) differ from other fuel cells. "
            "The SOC and the state of charge; a soc-like word, and pemfc written in lowercase. "
            "H2 is fed to the anode; h2 in lowercase is not the acronym.")
    assert lex.count(text) == {2: 2, 1: 1, 3: 2, 4: 1}                     # one capital letter is enough (H2)


def test_top_mean_depends_on_the_distribution_only():
    assert top_mean([3.0, 1.0], n_chunks=4, share=0.1) == 3.0                  # at least one chunk's worth
    assert top_mean([3.0, 1.0], n_chunks=20, share=0.1) == pytest.approx(2.0)  # top 2 of 20
    assert top_mean([3.0, 3.0, 1.0, 1.0], n_chunks=40, share=0.1) == pytest.approx(2.0)


def test_rollup_is_not_affected_by_length():
    # A book stored twice over gets exactly the same scores (docs/architecture.md verification).
    chunks = [[(1, 2.0), (2, 0.5)], [(1, 1.0)], [], [(2, 1.5)], [(1, 0.3), (3, 0.2)]] * 3
    positions = [(i, i + 1) for i in range(len(chunks))]
    once = {t.concept_id: t.score for t in rollup(chunks, positions, {})}
    twice = {t.concept_id: t.score for t in rollup(chunks * 2, positions * 2, {})}
    assert once == pytest.approx(twice)
    long = {t.concept_id: t.score for t in rollup(chunks + [[]] * 30, positions + [(99, 99)] * 30, {})}
    assert long[1] < once[1]                                  # padding dilutes coverage, it never inflates


def test_rollup_where_it_starts_and_broader_inheritance():
    chunks = [[], [(2, 2.0)], [(2, 1.0), (1, 0.2)]]
    tags = {t.concept_id: t for t in rollup(chunks, [(0, 1), (1, 3), (2, 5)], {2: [1], 1: [9]}, gamma=0.5)}
    assert (tags[2].first_chunk, tags[2].first_page, tags[2].n_chunks) == (1, 3, 2)
    assert tags[1].score == pytest.approx(0.5 * tags[2].score) and tags[1].inherited_from == 2
    assert tags[1].coverage == pytest.approx(1 / 3)                        # its own chunk, not the child's
    assert tags[9].score == pytest.approx(0.25 * tags[2].score)            # two levels up
    assert (tags[9].coverage, tags[9].n_chunks, tags[9].first_page) == (None, 0, 5)   # inherited only, starts where concept 1 does


def test_score_chunk_thresholds_and_wikipedia_fallback():
    p = Params(alpha=0.5, beta=4.0, tau=0.1, top_k=2)
    sig = ChunkSignals(1, 0, 1, {1: (0, 0.2), 2: (3, 0.01), 3: (0, 0.05), 50: (0, 0.3)})
    tags = score_chunk(sig, p, wiki={50})
    assert [t[0] for t in tags] == [1, 2]                     # 3: no label hit, below tau; 50: article concept strong
    assert tags[0][3] == pytest.approx(0.8) and tags[1][3] == pytest.approx(0.5 * math.log(4) + 0.04)
    weak = ChunkSignals(2, 1, 1, {3: (0, 0.05), 50: (0, 0.3)})
    assert score_chunk(weak, p, wiki={50}) == [(50, 0, 0.3, pytest.approx(0.7 * 1.2))]


def test_evaluate_precision_and_recall():
    sig = [ChunkSignals(1, 0, 2, {1: (2, 0.3), 2: (0, 0.2), 3: (0, 0.15)})]
    h = HoldOut({"d": {1, 4}}, {"d": sig}, set(), {})
    s = evaluate(h, Params())
    assert (s.p5, s.r10, s.ceiling5) == (pytest.approx(0.2), pytest.approx(0.5), pytest.approx(0.4))


# --- end to end ----------------------------------------------------------------

FC = ("The proton exchange membrane fuel cell stack converts hydrogen and oxygen into electricity; "
      "membrane hydration and cathode flooding limit the fuel cell. ")
MPC = ("Model predictive control optimizes the controller over a receding horizon with constraints; "
       "the model predictive control law is solved at every sampling step. ")


def _doc(conn, doc_id, kind, keywords, pages):
    text = "\f".join(pages)
    conn.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
                 "VALUES (?, ?, ?, 'ok', 'pdf', 'now')", (doc_id, kind, doc_id[:4]))
    conn.execute("INSERT INTO doc_text VALUES (?,?,?)", (doc_id, hashlib.sha256(text.encode()).hexdigest(), text))
    pos = 0
    for seq, page in enumerate(pages):
        conn.execute("INSERT INTO chunks(doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
                     "VALUES (?,?,?,?,?,?,?)", (doc_id, seq, pos, pos + len(page), seq + 1, seq + 1, len(page.split())))
        pos += len(page) + 1
    conn.executemany("INSERT INTO doc_keywords(doc_id, raw_keyword) VALUES (?,?)", [(doc_id, k) for k in keywords])


@pytest.fixture
def tagged_library(v4, source_paths, tmp_path):
    from studyapp.corpus.vectors import build_index, update_terms
    from studyapp.use.query import load_index
    from studyapp.vocab.profiles import build_profiles, save_profiles

    for i in range(3):
        _doc(v4, f"a{i}" * 32, "article", ["PEM fuel cell", "Model predictive control"], [FC * 3, MPC * 3])
    _doc(v4, "b" * 64, "book", [], ["Preface. My thanks go to my family and my colleagues. " * 10, MPC * 5, MPC * 4 + FC])
    v4.commit()
    update_terms(v4, jobs=1)
    index_dir = tmp_path / "vectors"
    build_index(v4, index_dir)
    build_vocab(v4)
    save_profiles(build_profiles(v4, load_index(index_dir)), index_dir)
    _mark_profiles_current(v4)
    return v4, source_paths.db, index_dir


def _mark_profiles_current(conn):
    """What `studyapp profiles` records once the profiles are saved."""
    from studyapp import db
    from studyapp.vocab.define import PROFILES_STAGE, _profiles_fingerprint
    db.set_fingerprint(conn, PROFILES_STAGE, _profiles_fingerprint(conn))
    conn.commit()


def test_stale_profiles_are_refused(tagged_library):
    from studyapp import db
    from studyapp.index.tagger import StaleProfiles
    conn, db_path, index_dir = tagged_library
    db.set_fingerprint(conn, "vocab", "rebuilt-since")                    # `studyapp vocab` ran after `define`
    conn.commit()
    with pytest.raises(StaleProfiles):
        tag_library(conn, db_path, index_dir, jobs=1)


def test_rejected_concepts_are_neither_tagged_nor_shown(tagged_library):
    conn, db_path, index_dir = tagged_library
    tag_library(conn, db_path, index_dir, jobs=1)
    mpc = find_concept(conn, "model predictive control")
    assert mpc in {t.concept_id for t in tags_of(conn, "b" * 64)}
    conn.execute("UPDATE concepts SET status = 'rejected' WHERE concept_id = ?", (mpc,))
    conn.commit()
    assert mpc not in {t.concept_id for t in tags_of(conn, "b" * 64)}     # hidden at once, before any retag
    tag_library(conn, db_path, index_dir, jobs=1, force=True)
    assert not conn.execute("SELECT count(*) FROM chunk_concepts WHERE concept_id = ?", (mpc,)).fetchone()[0]


def test_tag_library_end_to_end(tagged_library):
    conn, db_path, index_dir = tagged_library
    r = tag_library(conn, db_path, index_dir, jobs=1)
    assert r.tagged == 4 and r.chunk_tags > 0
    mpc, pem = find_concept(conn, "model predictive control"), find_concept(conn, "pem fuel cell")
    book = {t.concept_id: t for t in tags_of(conn, "b" * 64)}
    assert book[mpc].origin == "inferred" and book[mpc].first_page == 2      # where it starts: not the preface
    article = tags_of(conn, "a0" * 32)
    assert {t.concept_id for t in article if t.origin == "author"} == {mpc, pem}
    assert tag_library(conn, db_path, index_dir, jobs=1).tagged == 0         # unchanged

    # The owner's verdicts survive a full retag.
    set_verdict(conn, "b" * 64, mpc, "reject")
    set_verdict(conn, "b" * 64, pem, "accept")
    tag_library(conn, db_path, index_dir, jobs=1, force=True)
    book = {t.concept_id: t for t in tags_of(conn, "b" * 64)}
    assert mpc not in book and book[pem].verdict == "accept"
    assert all(p.concept_id != mpc or p.doc_id != "b" * 64 for p in review_queue(conn, band=(0, 99)))


def test_a_reextracted_document_is_retagged(tagged_library):
    conn, db_path, index_dir = tagged_library
    tag_library(conn, db_path, index_dir, jobs=1)
    book = "b" * 64
    before = conn.execute("SELECT count(*) FROM chunk_concepts JOIN chunks USING (chunk_id) WHERE doc_id = ?",
                          (book,)).fetchone()[0]
    assert before > 0
    # Re-extraction of unchanged text: new chunk ids (the tags on the old ones go with them).
    rows = conn.execute("SELECT seq, char_start, char_end, page_start, page_end, n_tokens FROM chunks "
                        "WHERE doc_id = ? ORDER BY seq", (book,)).fetchall()
    top = conn.execute("SELECT max(chunk_id) FROM chunks").fetchone()[0]
    conn.execute("DELETE FROM chunks WHERE doc_id = ?", (book,))
    conn.executemany("INSERT INTO chunks(chunk_id, doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
                     "VALUES (?,?,?,?,?,?,?,?)", [(top + 1 + i, book, *r) for i, r in enumerate(rows)])
    conn.execute("UPDATE documents SET ingested_at = 'later' WHERE doc_id = ?", (book,))
    conn.commit()
    r = tag_library(conn, db_path, index_dir, jobs=1)
    assert (r.tagged, r.unchanged) == (1, 3)
    after = conn.execute("SELECT count(*) FROM chunk_concepts JOIN chunks USING (chunk_id) WHERE doc_id = ?",
                         (book,)).fetchone()[0]
    assert after == before


def test_one_word_labels_give_no_hits_but_acronyms_do():
    lex = Lexicon([("control", 1, "pref"), ("model predictive control", 2, "pref"), ("mpc", 2, "acronym")])
    assert lex.count("Control of the plant: model predictive control (MPC) and more control.") == {2: 2}


def test_concept_prior_ranks_common_concepts_down():
    from studyapp.index.rollup import DocTag, concept_weights, ranked
    weights = concept_weights([[1, 2], [1, 3], [1, 4], [1, 5]])          # concept 1 in every document
    assert weights[1][0] == 4 and weights[2][0] == 1 and weights[1][1] < weights[2][1]
    tags = [DocTag(1, 1.0, 0.5, 2, 0, 1), DocTag(2, 0.9, 0.5, 2, 0, 1)]
    assert [t.concept_id for t in ranked(tags, weights)] == [2, 1]


def test_signal_pruning_keeps_label_hits_then_closest_profiles():
    import numpy as np
    from studyapp.index import tagger

    class FixedVectorizer:                                  # cosines given directly
        concept_ids = list(range(100, 160))
        column = {c: j for j, c in enumerate(concept_ids)}
        def cosines(self, texts):
            row = np.linspace(0.5, 0.01, len(self.concept_ids))
            row[10] = row[11] = 0.6                         # the two closest
            row[5] = row[1]                                 # ties with 101 for the last place
            return np.array([row])
    lex = Lexicon([("pem fuel cell", 159, "pref")])         # the lowest cosine, but a label hit
    old_max = tagger.MAX_SIGNALS
    try:
        tagger.MAX_SIGNALS = 5
        sig = tagger.signals(lex, FixedVectorizer(), ["a PEM fuel cell"], [(1, 0, 1)])[0]
    finally:
        tagger.MAX_SIGNALS = old_max
    assert sig.signals[159][0] == 1                          # label hit kept
    assert sorted(sig.signals) == [100, 101, 110, 111, 159]  # then the 4 closest; the tie goes to the lower id


def test_profile_digest_ignores_row_order():
    import numpy as np
    import scipy.sparse as sp
    from studyapp.vocab.profiles import Profiles, digest
    m = sp.csr_matrix(np.array([[0.6, 0.0, 0.8], [0.0, 1.0, 0.0]]))
    a = Profiles(m, [7, 3], {7: 0, 3: 1})
    b = Profiles(m[[1, 0]].tocsr(), [3, 7], {3: 0, 7: 1})
    assert digest(a) == digest(b)
    c = Profiles(sp.csr_matrix(np.array([[0.8, 0.0, 0.6], [0.0, 1.0, 0.0]])), [7, 3], {7: 0, 3: 1})
    assert digest(a) != digest(c)                               # a changed row still shows
