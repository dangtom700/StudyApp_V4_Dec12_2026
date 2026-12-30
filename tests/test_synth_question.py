"""Stage 1 of `studyapp synth`: a question into sub-queries and concepts."""
import pytest

from studyapp.synth.question import MAX_SUBQUERIES, content_words, decompose, parts
from synth_library import MPC, NMPC, add_concepts


@pytest.fixture
def concepts(v4):
    add_concepts(v4)
    return v4


@pytest.mark.parametrize("text, sides", [
    ("What is the effect of humidity on membrane life?", ["humidity", "membrane life"]),
    ("How does component degradation influence the optimizer?", ["component degradation", "the optimizer"]),
    ("robust MPC vs economic MPC", ["robust MPC", "economic MPC"]),
    ("What separates both fuel cells and batteries?", ["fuel cells", "batteries"]),
    ("Which control strategy buys the most life?", []),
])
def test_parts(text, sides):
    assert parts(text) == sides


def test_content_words_drop_the_asking():
    assert content_words("Which control strategy buys the most component life, and how?") == ["control", "component", "life"]


def test_a_question_only_about_methods_keeps_the_word():
    assert content_words("Which method is best?") == ["method"]


def test_the_question_comes_first_and_the_list_is_bounded(concepts):
    q = decompose(concepts, "How does degradation influence model predictive control?", also="fatigue, ageing")
    assert q.subqueries[0].why == "question" and "degradation" in q.subqueries[0].text
    assert [s.why for s in q.subqueries] == ["question", "also", "part", "part", "narrower"][:MAX_SUBQUERIES]
    assert (MPC, "model predictive control") in q.concepts


def test_about_names_the_subject_a_question_leaves_out(concepts):
    q = decompose(concepts, "Which strategy buys the most life?", about="MPC")
    assert q.concepts[0][0] == MPC
    assert "mpc" in q.subqueries[0].subject and "model predictive control" in q.subqueries[0].subject
    assert q.subqueries[0].rest == ["life"]
    assert any(s.text.startswith("nonlinear model predictive control") for s in q.subqueries)
    assert NMPC not in [c for c, _ in q.concepts]


def test_a_question_of_stop_words_only(concepts):
    assert decompose(concepts, "What is it?").subqueries == []
