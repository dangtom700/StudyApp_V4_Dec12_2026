"""Stages 2 and 3 of `studyapp synth`: retrieval, and claims with their page."""
import numpy as np
import pytest

from studyapp.corpus import vectors
from studyapp.synth.claims import Claim, candidates, clean, contrasts, extract, is_prose, quote_hash, sentences, verify
from studyapp.synth.evidence import fuse, retrieve
from studyapp.synth.question import decompose
from studyapp.use.query import load_index
from synth_library import DEGR, FC, FILLER, MPC, RL, add_concepts, add_doc, build

FATIGUE = ("Fatigue shortens the life of blades. This paper proposes model predictive control with a degradation limit. "
           "Results show that component degradation fell by 14% under model predictive control.")


@pytest.fixture
def library(v4, tmp_path, monkeypatch):
    monkeypatch.setattr(vectors, "VOCAB_MIN_DF", 1)
    add_concepts(v4)
    ids = {
        "blades": add_doc(v4, "Fatigue-aware MPC", [FATIGUE, FILLER + " The degradation limit in model predictive control "
                          "reduced component wear by 9% in every simulation run."], keywords=[MPC, DEGR], doi="10.1/Blades"),
        "copy": add_doc(v4, "Fatigue-aware MPC (copy)", [FATIGUE], keywords=[MPC, DEGR], doi="10.1/blades"),
        "learn": add_doc(v4, "Learning control", ["We propose reinforcement learning for games. " + FILLER], keywords=[RL]),
        "cells": add_doc(v4, "Fuel cells", ["Fuel cell stacks suffer degradation of the catalyst layer. " + FILLER], keywords=[FC]),
        "book": add_doc(v4, "Predictive Control", ["Model predictive control solves an optimal control problem at each step. "
                        + FILLER, FILLER], kind="book"),
    }
    build(v4, tmp_path / "vectors")
    return v4, load_index(tmp_path / "vectors"), ids


def find(library, text="How does degradation influence model predictive control?"):
    conn, index, _ = library
    return retrieve(conn, index, decompose(conn, text))


def test_fuse_shares_a_searchs_weight_among_its_runs():
    one, _ = fuse([("vector", ["a"]), ("fts", ["b"])])
    many, found = fuse([("vector", ["a"]), ("vector", ["a"]), ("fts", ["b"])])
    assert one["a"] == pytest.approx(many["a"]) == pytest.approx(many["b"])
    assert found == {"a": ["vector"], "b": ["fts"]}


def test_the_paper_on_the_question_ranks_first_and_once(library):
    _, _, ids = library
    ev = find(library)
    articles = [d.doc_id for d in ev.docs if d.kind == "article"]
    assert articles[0] in (ids["blades"], ids["copy"])
    assert not {ids["blades"], ids["copy"]} <= set(articles)            # one paper held twice
    assert ids["book"] in [d.doc_id for d in ev.docs]
    assert {"vector", "abstract", "fts", "concepts"} <= set(ev.docs[0].found_by)


def test_every_claim_is_the_documents_own_text_on_its_page(library):
    conn, index, _ = library
    ev = find(library)
    claims = extract(candidates(conn, index, ev))
    assert claims and verify(conn, claims) == []
    assert any(c.finding and "14%" in c.text and c.page == 1 for c in claims)
    top = claims[0]
    assert verify(conn, [Claim(top.doc_id, top.kind, top.page + 1, top.start, top.end, top.text, 1, True)])
    assert verify(conn, [Claim(top.doc_id, top.kind, top.page, top.start, top.end, top.text + " not", 1, True)])


def test_a_claim_deep_in_a_paper_carries_its_page(library):
    conn, index, ids = library
    conn.execute("UPDATE documents SET doi = NULL WHERE doc_id = ?", (ids["copy"],))      # two papers now, both read
    ev = find(library)
    pages = {c.page for c in extract(candidates(conn, index, ev)) if c.doc_id == ids["blades"] and "9%" in c.text}
    assert pages == {2}


def test_a_dropped_quote_does_not_return(library):
    conn, index, _ = library
    ev = find(library)
    first = extract(candidates(conn, index, ev))[0]
    assert first.hash not in {c.hash for c in extract(candidates(conn, index, ev, dropped={first.hash}))}


def test_the_subject_is_matched_as_a_phrase_not_by_its_stems(library):
    """"model predictive control" shares its stems with "prediction model": only a name of the subject counts."""
    conn, index, ids = library
    ev = find(library)
    assert ev.subject.search("an MPC controller") and ev.subject.search("Model-predictive  control")
    assert not ev.subject.search("the control of a prediction model")
    predict, degrad = index.col["predict"], index.col["degrad"]
    assert ev.q[predict] > 0 and ev.asked[predict] == 0 and ev.asked[degrad] > 0


def test_a_question_nothing_matches(library):
    ev = find(library, "zymurgy quokka?")
    assert ev.docs == [] and ev.chunks == [] and not np.any(ev.q)


def test_sentences_keep_abbreviations_and_stop_at_pages():
    text = "Smith et al. Found it in Fig. 3 again. Next one here.\fNew page starts."
    assert [text[a:b] for a, b in sentences(text)] == ["Smith et al. Found it in Fig. 3 again.", "Next one here.", "New page starts."]


def test_a_section_number_is_not_part_of_the_sentence():
    text = "It cut hydrogen use in all tests. 1. Introduction follows here. It fell to 3."
    assert [text[a:b] for a, b in sentences(text)] == ["It cut hydrogen use in all tests.", "Introduction follows here.", "It fell to 3."]


def test_clean_joins_soft_hyphens_and_hashes_ignore_spacing():
    assert clean("degra\xad\ndation  of\ncells") == "degradation of cells"
    assert quote_hash("d", "Cells  degrade.") == quote_hash("d", "cells degrade")


@pytest.mark.parametrize("text, ok", [
    ("The controller reduced hydrogen use by a wide margin in every test.", True),
    ("Too short to count.", False),
    ("Energy 67 (2023) 107543 9 The charging strategy was compared with the proposed one.", False),
    ("Inadditiontothedisturbancescausedbythe parameters the load also varies over time here.", False),
    ("The rest of this paper is organized as follows and the theory comes first.", False),
    ("Fig. 3 shows the measured voltage of the stack over a long time.", False),
    ("Kim, Y.B. and Noah, S.T., 1990, Bifurcation analysis for a modified rotor with bearing clearances.", False),
    ("The weight 푊 of the controller was set to a fixed value in every test.", False),
    ("X 1 2 3 4 5 6 7 8 9 a b c d e.", False),
    ("Zerafat, Optimal PID plus fuzzy controller design for a PEM fuel cell air feed system using differential evolution, Int.", False),
    ("Counter measures \x01 Avoidance of highly transient operation. \x01 Avoidance of high cell voltage or idling.", False),
    ("Processes 2023, 11, 3229 18 of 24 As mentioned above the coefficients of the controller are hard to read.", False),
])
def test_is_prose(text, ok):
    assert is_prose(text) is ok
