"""Stages 6 and 8: unexplored connections (`studyapp ideas`)."""
import pytest

from studyapp import cli, db
from studyapp.synth import discover
from studyapp.synth.discover import _rows, build_graph, evaluate, ideas, related_labels
from studyapp.synth.note import save_ticks
from studyapp.synth.pipeline import with_quotes
from studyapp.index.tagger import load_lexicon
from studyapp.corpus.fts import build_fts
from synth_library import LABELS, add_doc

A, B1, B2, C, KNOWN, VAGUE, CHILD = range(1, 8)
NAMES = {A: "predictive control", B1: "speed control", B2: "servo drive", C: "pneumatic cylinder", KNOWN: "thermal storage",
         VAGUE: "review", CHILD: "robust predictive control"}


@pytest.fixture
def graph(source_paths, monkeypatch):
    monkeypatch.setattr(cli, "load_paths", lambda: source_paths)
    monkeypatch.setitem(LABELS, 0, "")
    LABELS_BEFORE = dict(LABELS)
    LABELS.update(NAMES)
    conn = db.connect(source_paths.db)
    conn.executemany("INSERT INTO concepts VALUES (?, ?, 'article', 5, 'active')", NAMES.items())
    conn.executemany("INSERT INTO concept_labels VALUES (?, ?, 'pref', 5)", NAMES.items())
    conn.execute("INSERT INTO concept_relations VALUES (?, ?, 'broader', 1.0)", (CHILD, A))
    n = 0
    for x in (A, C, KNOWN, VAGUE, CHILD):
        for b in (B1, B2):
            for _ in range(2):
                n += 1
                add_doc(conn, f"Paper {n}", [f"This paper proposes {NAMES[x]} together with {NAMES[b]} for a test rig in case {n}."],
                        keywords=[x, b], year=2025, doi=f"10.1/{n}")
    add_doc(conn, "Handbook", [f"The {NAMES[A]} of {NAMES[KNOWN]} is standard practice in chapter {i}." for i in range(12)], kind="book")
    build_fts(conn)
    yield conn
    conn.close()
    LABELS.clear()
    LABELS.update(LABELS_BEFORE)


def pairs(found):
    return {frozenset((i.a, i.c)) for i in found}


def test_an_idea_shares_bridges_but_no_article(graph):
    found = ideas(graph, [A])
    assert pairs(found) == {frozenset((A, C))}          # not the known pair, the vague one or the narrower concept
    assert {b for b, _ in found[0].bridges} == {B1, B2} and found[0].together == 0


def test_a_known_pair_can_still_be_asked_for(graph):
    (i,) = ideas(graph, [A], target=KNOWN)
    assert i.together == discover.KNOWN_TOGETHER


def test_a_second_copy_of_a_paper_counts_once(graph):
    before = build_graph(_rows(graph)).df.sum()
    add_doc(graph, "Paper 1 again", ["The same paper."], keywords=[A, B1], doi="10.1/1")
    assert build_graph(_rows(graph)).df.sum() == before


def test_a_dropped_idea_does_not_return(graph):
    save_ticks(graph, "k", {}, {(A, C): "drop"})
    assert ideas(graph, [A]) == []
    save_ticks(graph, "k", {}, {(A, C): None})
    assert pairs(ideas(graph, [A])) == {frozenset((A, C))}


def test_quotes_name_both_halves(graph):
    (i,) = with_quotes(graph, ideas(graph, [A]), load_lexicon(graph))
    bridge, left, right = i.quotes[0]
    assert NAMES[A] in left.text and NAMES[bridge] in left.text
    assert NAMES[C] in right.text and NAMES[bridge] in right.text


def test_related_labels():
    assert related_labels("fuel cell", "pem fuel cell") and not related_labels("fuel cell", "solar cell")


def test_the_time_split_finds_a_link_made_later(graph):
    for n in range(3):
        add_doc(graph, f"Later {n}", ["Later work."], keywords=[A, C], year=2026, doi=f"10.2/{n}")
    r = evaluate(graph, 2026)
    assert (r.before, r.after, r.links) == (20, 3, 1)
    assert {row[0] for row in r.rows} == {"popularity", "bridges"}


def test_the_command(graph, capsys):
    assert cli.main(["ideas", "predictive control", "--quotes"]) == 0
    out = capsys.readouterr().out
    assert "predictive control ~ pneumatic cylinder" in out and "speed control" in out
    assert cli.main(["ideas", "no such thing"]) == 1 and cli.main(["ideas"]) == 1
    assert cli.main(["ideas", "--eval"]) == 0
