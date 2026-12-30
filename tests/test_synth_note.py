"""Stages 4, 5, 7 and 9 of `studyapp synth`: themes, relations, the note and its ticks."""
import json
import re

import numpy as np
import pytest

from studyapp import cli, db
from studyapp.config import Paths
from studyapp.corpus import vectors as doc_vectors
from studyapp.index.tagger import load_lexicon
from studyapp.synth import nli, pipeline
from studyapp.synth.claims import Claim, verify
from studyapp.synth.note import read_ticks, save_ticks, write_note
from studyapp.synth.pipeline import NotVerbatim, gaps, question_key, store, synthesize
from studyapp.synth.question import Question
from studyapp.synth.relations import opposite, relate
from studyapp.synth.themes import OTHER, Theme, lexrank, pick, themes
from studyapp.use.export_obsidian import MARKER
from studyapp.use.query import load_index
from synth_library import BATTERY, DEGR, FATIGUE, FC, FILLER, LABELS, MPC, RL, add_concepts, add_doc, build

QUESTION = "How does degradation influence model predictive control?"


@pytest.fixture
def library(source_paths, monkeypatch):
    monkeypatch.setattr(doc_vectors, "VOCAB_MIN_DF", 1)
    monkeypatch.setattr(cli, "load_paths", lambda: source_paths)
    conn = db.connect(source_paths.db)
    add_concepts(conn)
    for n, (subject, extra) in enumerate([("battery storage", [BATTERY]), ("battery storage", [BATTERY]), ("fuel cell", [FC]),
                                          ("fuel cell", [FC]), ("fatigue load", [FATIGUE]), ("fatigue load", [FATIGUE])]):
        add_doc(conn, f"Paper {n} on {subject}", [
            f"This paper proposes model predictive control of a {subject} system. Results show that the {subject} degradation "
            f"fell by {10 + n}% with model predictive control. " + FILLER,
            f"There is a trade-off between {subject} degradation and tracking error in model predictive control number {n}."],
            keywords=[MPC, *extra])
    build(conn, source_paths.db.parent / "vectors")
    yield conn, load_index(source_paths.db.parent / "vectors"), source_paths
    conn.close()


def run(library, **kw):
    conn, index, paths = library
    s = synthesize(conn, index, QUESTION, find_ideas=False, **kw)
    path, status = write_note(conn, s, paths.root / "notes")
    if status != "skipped":
        store(conn, s)
    return s, path, status


def claim(text, doc="d1", score=1.0, finding=True, kept=False):
    return Claim(doc, "article", 1, 0, len(text), text, score, finding, kept)


# --- themes ----------------------------------------------------------------------------------

def test_themes_split_by_subject_and_lose_no_claim(library):
    conn, index, _ = library
    claims = [claim(f"The {word} {tail} in the test run.", f"d{i}{j}") for i, word in enumerate(("battery storage", "fuel cell", "fatigue load"))
              for j, tail in enumerate(("system was measured", "system was modelled", "system was controlled"))]
    out = themes(claims, index, load_lexicon(conn), LABELS)
    assert sorted(c.hash for t in out for c in t.claims) == sorted(c.hash for c in claims)
    assert {"battery storage", "fuel cell", "fatigue load"} <= {t.label.split(",")[0] for t in out if t.label != OTHER}


def test_pick_keeps_the_owners_quotes_and_limits_a_document():
    claims = [claim(f"sentence {i}", "same", 1 - i / 10) for i in range(4)] + [claim("kept", "other", 0.01, kept=True)]
    shown = pick(claims, np.eye(5), 4)
    assert shown[0].text == "kept" and sum(c.doc_id == "same" for c in shown) == 2


def test_lexrank_favours_the_shared_claim():
    sim = np.array([[1, .6, .6, 0], [.6, 1, 0, 0], [.6, 0, 1, 0], [0, 0, 0, 1.]])
    assert lexrank(sim).argmax() == 0


def test_a_theme_is_not_named_after_the_question(library):
    conn, index, _ = library
    names = {1: "pem fuel cell degradation", 2: "fuel cell", 3: "carbon corrosion"}

    class Lexicon:
        def count(self, text):
            return {2: 1, 3: 1}
    claims = [claim(f"The fuel cell showed carbon corrosion in run {w}.", w) for w in ("one", "two", "three")]
    assert [t.label for t in themes(claims, index, Lexicon(), names, question_concepts={1})] == ["carbon corrosion"]


def test_a_concept_spoken_of_in_other_words_is_not_a_gap():
    class Lexicon:
        def count(self, text):
            return {2: 1} if "PEMFC" in text else {}
    q = Question("What causes it?", None, [], [(1, "pem fuel cell degradation")])
    names = {1: "pem fuel cell degradation", 2: "pem fuel cell"}
    told = [claim("Degradation of the PEMFC was fast.", f"d{i}") for i in range(9)]
    silent = [claim("Corrosion of the PEMFC was fast.", f"d{i}") for i in range(9)]
    assert "pem fuel cell degradation" not in {g.what for g in gaps(q, told, Lexicon(), names)}
    assert "pem fuel cell degradation" in {g.what for g in gaps(q, silent, Lexicon(), names)}


# --- relations -------------------------------------------------------------------------------

UP = claim("The strategy increases hydrogen consumption in the stack.", "a")
DOWN = claim("Hydrogen consumption was reduced by the strategy in the stack.", "b")


def test_opposite_directions():
    assert opposite(UP, DOWN) in ("hydrogen", "consumption")
    assert opposite(UP, UP) is None


def test_a_conflict_needs_the_model_to_agree():
    t, sims = [Theme("x", [UP, DOWN], [])], [np.array([[1, .6], [.6, 1]])]
    says = lambda c, e: lambda pairs: [{"contradiction": c, "entailment": e, "neutral": 0.0}] * len(pairs)      # noqa: E731
    assert [r.kind for r in relate(t, sims)] == ["conflict"]
    assert [r.kind for r in relate(t, sims, says(0.99, 0))] == ["conflict"]
    assert relate(t, sims, says(0.2, 0)) == []


def test_agreement_needs_both_ways_and_two_papers():
    a, b = claim("One thing holds.", "a"), claim("The same thing holds.", "b")
    one_way = lambda pairs: [{"contradiction": 0, "entailment": 0.99 if p[0] == a.text else 0.1, "neutral": 0} for p in pairs]  # noqa: E731
    both = lambda pairs: [{"contradiction": 0, "entailment": 0.99, "neutral": 0}] * len(pairs)                  # noqa: E731
    sim = [np.array([[1, .5], [.5, 1]])]
    assert relate([Theme("x", [a, b], [])], sim, one_way) == []
    assert [r.kind for r in relate([Theme("x", [a, b], [])], sim, both)] == ["agree"]
    c = claim("It holds as well.", "c")                       # one sentence is matched once, not with every other
    assert len(relate([Theme("x", [a, b, c], [])], [np.array([[1, .5, .5], [.5, 1, .5], [.5, .5, 1]])], both)) == 1
    b.doc_id = "a"
    assert relate([Theme("x", [a, b], [])], sim, both) == []


def test_nli_without_the_model_says_how_to_get_it(tmp_path):
    with pytest.raises(nli.NoModel, match="--get-models"):
        nli.Nli(tmp_path)


def test_nli_real_model():
    from studyapp.config import load_paths
    try:
        model = nli.Nli(nli.model_dir(load_paths().db))
    except nli.NoModel as e:
        pytest.skip(str(e))
    long, short = ("MPC extends battery life by 7%.", "Predictive control prolongs battery lifetime."), ("It fell.", "It rose.")
    a, b = model([long, short])
    assert a["entailment"] > 0.9 and b["contradiction"] > 0.9
    assert model([long])[0]["entailment"] == pytest.approx(a["entailment"], abs=0.05)        # padding changes nothing


# --- the note --------------------------------------------------------------------------------

def test_every_stored_quote_is_the_documents_text_and_every_link_is_an_export_name(library):
    conn, _, _ = library
    s, path, status = run(library)
    text = path.read_text(encoding="utf-8")
    assert status == "written" and "## At a glance" in text and "## Theme: " in text and "trade-off between" in text
    rows = conn.execute("SELECT s.doc_id, s.page, s.char_start, s.char_end, s.text FROM synth_claims s WHERE question_key = ?", (s.key,)).fetchall()
    assert rows and verify(conn, [Claim(d, "article", p, a, b, t, 1, True) for d, p, a, b, t in rows]) == []
    assert {h for h in re.findall(r"<!--q:([0-9a-f]+)-->", text)} <= {h for (h,) in conn.execute("SELECT quote_hash FROM synth_claims")}
    assert "](../../articles/Paper%200%20on%20battery%20storage.md)" in text


def test_a_rerun_changes_nothing_and_keeps_the_owners_text(library):
    _, path, _ = run(library)
    assert run(library)[2] == "unchanged"
    path.write_text(path.read_text(encoding="utf-8") + "\nMy synthesis.\n", encoding="utf-8")
    path.write_text(path.read_text(encoding="utf-8").replace("## Theme", "## Altered"), encoding="utf-8")
    assert run(library)[2] == "written"
    text = path.read_text(encoding="utf-8")
    assert text.endswith("My synthesis.\n") and "## Altered" not in text


def test_an_owners_file_is_never_overwritten(library):
    _, path, _ = run(library)
    path.write_text("mine", encoding="utf-8")
    assert run(library)[2] == "skipped" and path.read_text(encoding="utf-8") == "mine"


def tick(path, mark, n=0):
    lines = path.read_text(encoding="utf-8").split("\n")
    at = [i for i, line in enumerate(lines) if "<!--q:" in line and line.startswith("- [")][n]
    lines[at] = re.sub(r"^- \[.\]", f"- [{mark}]", lines[at])
    path.write_text("\n".join(lines), encoding="utf-8")
    return re.search(r"<!--q:([0-9a-f]+)-->", lines[at])[1]


def test_a_dropped_quote_stays_out_until_its_mark_is_cleared(library):
    conn, _, _ = library
    s, path, _ = run(library)
    h = tick(path, "-")
    assert save_ticks(conn, s.key, *read_ticks(path, s.key)) == 1
    s, path, _ = run(library)
    assert h not in {c.hash for c in s.claims} and "## Dropped" in path.read_text(encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    path.write_text(re.sub(rf"^- \[-\] (.*<!--q:{h}-->)$", r"- [ ] \1", text, flags=re.M), encoding="utf-8")
    save_ticks(conn, s.key, *read_ticks(path, s.key))
    assert h in {c.hash for c in run(library)[0].claims}


def test_a_kept_quote_stays_when_the_search_no_longer_finds_it(library, monkeypatch):
    conn, _, _ = library
    s, path, _ = run(library)
    h = tick(path, "x")
    save_ticks(conn, s.key, *read_ticks(path, s.key))
    monkeypatch.setattr(pipeline.stage3, "extract", lambda found, **kw: [c for doc in found for c in doc if c.hash != h][:8])
    s, path, _ = run(library)
    assert h in {c.hash for t in s.themes for c in t.shown}
    assert f"<!--q:{h}-->" in path.read_text(encoding="utf-8") and "- [x] " in path.read_text(encoding="utf-8")


def test_ticks_of_another_question_are_not_read(library):
    _, path, _ = run(library)
    tick(path, "x")
    assert read_ticks(path, "another") == ({}, {})
    assert read_ticks(path.with_name("none.md"), "another") == ({}, {})


def test_a_quote_that_is_not_the_documents_text_stops_the_run(library, monkeypatch):
    conn, index, _ = library
    real = pipeline.stage3.extract

    def altered(found, **kw):
        out = real(found, **kw)
        out[0].text += " indeed"
        return out
    monkeypatch.setattr(pipeline.stage3, "extract", altered)
    with pytest.raises(NotVerbatim):
        synthesize(conn, index, QUESTION, find_ideas=False)


def test_question_key_ignores_spelling_not_subject():
    assert question_key("How does it age?", "MPC") == question_key("how does it  age", "mpc")
    assert question_key("How does it age?", "MPC") != question_key("How does it age?", "PEMFC")


def test_no_evidence_still_gives_a_note(library):
    conn, index, paths = library
    s = synthesize(conn, index, "zymurgy quokka?", find_ideas=False)
    path, status = write_note(conn, s, paths.root / "notes")
    assert status == "written" and "No sentence in the library answers this" in path.read_text(encoding="utf-8")


def test_the_command(library, capsys):
    _, _, paths = library
    assert cli.main(["synth", QUESTION, "--no-nli"]) == 0
    out = capsys.readouterr().out
    assert "claims from" in out and "written: " in out
    assert MARKER in next((paths.root / "notes" / "syntheses" / "evidence").glob("*.md")).read_text(encoding="utf-8")
    assert cli.main(["synth"]) == 1


def test_eval_reads_the_owners_notes_only(library, capsys):
    _, _, paths = library
    links = "\n".join(f"| [p](../articles/Paper%20{n}%20on%20{s}.md) |" for n, s in enumerate(
        ["battery%20storage"] * 2 + ["fuel%20cell"] * 2 + ["fatigue%20load"] * 2))
    folder = paths.root / "notes" / "syntheses"
    assert cli.main(["synth", "--eval"]) == 1
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Mine.md").write_text(f"---\nquestion: {json.dumps(QUESTION)}\n---\n{links}\n", encoding="utf-8")
    assert cli.main(["synth", "--eval"]) == 0
    out = capsys.readouterr().out
    assert "Mine (6 articles)" in out and "synth: 1.00" in out
