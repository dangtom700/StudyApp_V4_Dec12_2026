"""Flashcards: Anki cards from the library's own definitions (use/flashcards.py, `studyapp flashcards`)."""
import pytest

from studyapp.use.flashcards import HEADER, cards, write_anki

MPC, FLOT, PCM2, WIKI_ONLY, WEAK, SKIPPED, CANDIDATE, WIKI_TOPIC, NONE = range(1, 10)
BOOK, ART = "b0" * 32, "a0" * 32


@pytest.fixture
def library(v4):
    concepts = [(MPC, "model predictive control", "article", "active"), (FLOT, "flotation", "article", "active"),
                (PCM2, "phase change material", "article", "active"),
                (WIKI_ONLY, "observer", "article", "active"), (WEAK, "renewable", "article", "active"),
                (SKIPPED, "pyrite", "article", "active"), (CANDIDATE, "odd idea", "article", "candidate"),
                (WIKI_TOPIC, "entropy", "wikipedia", "active"), (NONE, "fuzzy control", "article", "active")]
    v4.executemany("INSERT INTO concepts VALUES (?, ?, ?, 5, ?)", concepts)
    v4.executemany("INSERT INTO concept_labels VALUES (?, ?, 'pref', 1)", [(c, label) for c, label, _, _ in concepts])
    v4.executemany("INSERT INTO concept_labels VALUES (?, ?, 'acronym', 1)",
                   [(MPC, "mpc"), (FLOT, "pcm"), (PCM2, "pcm")])           # two concepts share PCM
    v4.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
               "VALUES (?, 'book', 'Predictive Control', 'ok', 'pdf', 'now')", (BOOK,))
    v4.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
               "VALUES (?, 'article', 'Flotation today', 'ok', 'pdf', 'now')", (ART,))
    ids = []
    for seq in range(5):
        cur = v4.execute("INSERT INTO chunks(doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
                         "VALUES (?, ?, 0, 1, ?, ?, 1)", (BOOK, seq, 10 + seq, 10 + seq))
        ids.append(cur.lastrowid)
    v4.execute("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 0.5, 4, 'inferred')",
               (BOOK, MPC))
    v4.executemany("INSERT INTO chunk_concepts VALUES (?, ?, 1, 0.5, 0.5)", [(c, MPC) for c in ids[:4]])

    def define(cid, text, kind, score, doc=None, page=None, primary=1):
        v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, doc_id, page_no, score, is_primary) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)", (cid, text, kind, doc, page, score, primary))

    define(MPC, "MPC predicts the plant's future with a model.", "mined", 0.7, BOOK, 12)
    define(FLOT, "Flotation separates <b> minerals & ores\tby\nbubbles.", "mined", 0.5, ART, 3)
    define(PCM2, "A PCM stores latent heat.", "mined", 0.4, ART, 1)
    define(PCM2, "Phase change materials store heat when they melt.", "manual", None)
    define(WIKI_ONLY, "An observer estimates the state.", "wikipedia", 1.0)
    define(WEAK, "Renewable is used.", "mined", 0.1, ART, 2)
    define(SKIPPED, "Pyrite is iron sulfide.", "mined", 0.6, ART, 4)
    define(CANDIDATE, "An odd idea is odd.", "mined", 0.9, ART, 5)
    define(WIKI_TOPIC, "Entropy is disorder.", "mined", 0.9, ART, 6)
    v4.executemany("INSERT INTO concept_knowledge VALUES (?, ?, 'now')", [(SKIPPED, "skip"), (FLOT, "known")])
    v4.commit()
    return v4


def _defs(result):
    return {c.guid: c for c in result if c.guid.startswith("studyapp-c")}


def test_only_active_article_concepts_with_a_library_definition(library):
    assert set(_defs(cards(library))) == {f"studyapp-c{MPC}", f"studyapp-c{FLOT}", f"studyapp-c{PCM2}"}


def test_back_has_the_definition_its_source_and_the_book(library):
    by = _defs(cards(library))
    mpc = by[f"studyapp-c{MPC}"]
    assert mpc.front == "Model predictive control"
    assert "MPC predicts the plant&#x27;s future with a model." in mpc.back
    assert "Predictive Control, p. 12" in mpc.back and "read more: Predictive Control, pp. 10–13" in mpc.back
    assert mpc.tags == ["studyapp", "open"]
    assert by[f"studyapp-c{FLOT}"].tags == ["studyapp", "known"]
    assert "read more" not in by[f"studyapp-c{FLOT}"].back                       # no book treats it


def test_manual_definition_wins(library):
    back = _defs(cards(library))[f"studyapp-c{PCM2}"].back
    assert "Phase change materials store heat when they melt." in back and "latent" not in back
    assert ", p. " not in back                                                    # a manual one has no source


def test_acronym_cards(library):
    acr = {c.guid: c for c in cards(library) if c.guid.startswith("studyapp-a")}
    assert set(acr) == {f"studyapp-a{MPC}-MPC", f"studyapp-a{FLOT}-PCM", f"studyapp-a{PCM2}-PCM"}
    assert acr[f"studyapp-a{MPC}-MPC"].front == "MPC" and acr[f"studyapp-a{MPC}-MPC"].back == "Model predictive control"
    assert acr[f"studyapp-a{MPC}-MPC"].tags == ["studyapp", "open", "acronym"]


def test_ticks_given_override_the_stored_ones(library):
    guids = {c.guid for c in cards(library, ticks={MPC: "skip", SKIPPED: None})}
    assert f"studyapp-c{MPC}" not in guids and f"studyapp-a{MPC}-MPC" not in guids
    assert f"studyapp-c{SKIPPED}" in guids                                       # unticked: back


def test_file_format(library, tmp_path):
    path = tmp_path / "anki.txt"
    write_anki(cards(library), path)
    lines = path.read_text(encoding="utf-8").split("\n")
    assert lines[:7] == HEADER == ["#separator:tab", "#html:true", "#notetype:Basic", "#deck:StudyApp",
                                   "#guid column:1", "#tags column:4",
                                   "#if matches:update current"]    # whatever the last import chose (review)
    rows = [x for x in lines[7:] if x]
    assert len(rows) == 6 and all(x.count("\t") == 3 for x in rows)
    flot = next(x for x in rows if x.startswith(f"studyapp-c{FLOT}\t"))
    assert "&lt;b&gt; minerals &amp; ores by bubbles." in flot
    assert flot.endswith("\tstudyapp known")


def test_cli_flashcards(library, source_paths, monkeypatch, capsys, tmp_path):
    from studyapp import cli
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    out = tmp_path / "x" / "anki.txt"                       # the folder doesn't exist yet
    assert cli.main(["flashcards", "--out", str(out), "--vault", str(tmp_path / "notes")]) == 0
    text = capsys.readouterr().out
    assert out.exists() and "3 definitions" in text and "3 acronyms" in text
    assert "flashcards" not in cli.LOCKED_COMMANDS


def test_cli_flashcards_applies_the_queue_notes_unstored_ticks(library, source_paths, monkeypatch, capsys, tmp_path):
    """A card imported by mistake can't be taken back by importing again (review finding)."""
    from studyapp import cli
    from studyapp.use.export_reports import export_reports
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    vault = tmp_path / "notes"
    export_reports(library, vault)
    note = vault / "reports" / "queue.md"
    text = note.read_text(encoding="utf-8")
    line = next(x for x in text.splitlines() if x.startswith("- [ ]") and "[Model predictive control](" in x)
    note.write_text(text.replace(line, "- [-]" + line[5:]), encoding="utf-8")
    out = tmp_path / "anki.txt"
    assert cli.main(["flashcards", "--out", str(out), "--vault", str(vault)]) == 0
    assert f"studyapp-c{MPC}\t" not in out.read_text(encoding="utf-8")
    assert "not yet stored" in capsys.readouterr().out
