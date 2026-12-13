"""Reading queue: what fills the gaps in what you know (use/queue.py, `studyapp queue`, reports/queue.md)."""
import re

import pytest

from studyapp import cli
from studyapp.use.export_obsidian import MARKER
from studyapp.use.export_reports import export_reports
from studyapp.use.queue import PAGES, pages, queue, read_queue_ticks

MPC, FLOT, FC, WIKI, MODEL = 1, 2, 3, 4, 5
FOCUSED, HANDBOOK, BANNED = "f0" * 32, "h0" * 32, "r0" * 32
REVIEW, PLAIN, FC_ART = "a1" * 32, "a2" * 32, "a3" * 32


@pytest.fixture
def library(v4):
    concepts = [(MPC, "model predictive control", "article", 30), (FLOT, "flotation", "article", 20),
                (FC, "fuel cell", "article", 50), (WIKI, "entropy", "wikipedia", 0), (MODEL, "model", "article", 2)]
    v4.executemany("INSERT INTO concepts VALUES (?, ?, ?, ?, 'active')", concepts)
    v4.executemany("INSERT INTO concept_labels VALUES (?, ?, 'pref', 1)", [(c, label) for c, label, _, _ in concepts])
    chunk_ids: dict[tuple[str, int], int] = {}

    def doc(doc_id, kind, title, pages):        # one chunk per page given
        v4.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
                   "VALUES (?, ?, ?, 'ok', 'pdf', 'now')", (doc_id, kind, title))
        for seq, page in enumerate(pages):
            cur = v4.execute("INSERT INTO chunks(doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
                             "VALUES (?, ?, 0, 1, ?, ?, 1)", (doc_id, seq, page, page))
            chunk_ids[doc_id, seq] = cur.lastrowid

    def tag(doc_id, concept, seqs, origin="inferred"):
        v4.execute("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 0.5, ?, ?)",
                   (doc_id, concept, len(seqs), origin))
        v4.executemany("INSERT INTO chunk_concepts VALUES (?, ?, 1, 0.5, 0.5)",
                       [(chunk_ids[doc_id, s], concept) for s in seqs])

    doc(FOCUSED, "book", "Predictive Control", list(range(1, 20)) + [80])  # 20 chunks, the last on page 80
    tag(FOCUSED, MPC, [2, 3, 4, 5, 6, 19])          # pages 3-7 together, and page 80 apart
    doc(HANDBOOK, "book", "Control Handbook", list(range(1, 101)))        # 100 chunks
    tag(HANDBOOK, MPC, list(range(40, 48)))          # 8 tagged chunks: more, but 8% of the book
    doc(BANNED, "book", "All About MPC", list(range(1, 10)))
    tag(BANNED, MPC, list(range(9)))                 # the most focused, but the owner rejected the tag
    v4.execute("INSERT INTO tag_review VALUES (?, ?, 'reject', 'now')", (BANNED, MPC))
    doc(PLAIN, "article", "MPC of a boiler", [1, 2, 3, 4, 5, 6])
    tag(PLAIN, MPC, [], origin="author")
    tag(PLAIN, MPC, [0, 1, 2, 3, 4])
    doc(REVIEW, "article", "A review of model predictive control", [1, 2])
    tag(REVIEW, MPC, [], origin="author")
    tag(REVIEW, FLOT, [], origin="author")
    doc(FC_ART, "article", "Fuel cells", [1])
    tag(FC_ART, FC, [], origin="author")
    tag(FC_ART, MODEL, [], origin="author")
    tag(FOCUSED, WIKI, [0, 1, 7])
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, doc_id, score, is_primary) VALUES "
               "(?, 'Model predictive control is a method of process control that uses a model.  It is used "
               "in chemical plants. It came from industry.', 'mined', ?, 0.8, 1)", (MPC, FOCUSED))
    v4.execute("INSERT INTO concept_knowledge VALUES (?, 'known', 'then')", (FC,))
    v4.commit()
    return v4


def _ids(gaps):
    return [g.concept_id for g in gaps]


def test_gaps_by_demand_without_the_ticked_ones(library):
    q = queue(library)
    assert _ids(q.open) == [MPC, FLOT, MODEL]       # demand 30, 20, 2; entropy has none; fuel cell is known
    assert _ids(q.known) == [FC] and q.skipped == []


def test_a_gap_has_a_definition_the_focused_book_with_its_pages_and_a_review(library):
    g = queue(library).open[0]
    assert g.label == "model predictive control" and g.demand == 30
    assert (g.books, g.articles) == (2, 2)           # substantive, the rejected book left out
    assert g.definition == "Model predictive control is a method of process control that uses a model."
    assert g.book.doc_id == FOCUSED                  # 6 of 20 chunks beats 8 of 100
    assert g.book.pages == (3, 7)                    # the densest stretch, not page 80 on its own
    assert g.article.doc_id == REVIEW                # a review first, though PLAIN has more chunks
    flot = queue(library).open[1]
    assert flot.book is None and flot.article.doc_id == REVIEW and flot.definition is None


def test_a_book_on_the_concept_throughout_is_read_from_its_start(library):
    chunks = [c for (c,) in library.execute("SELECT chunk_id FROM chunks WHERE doc_id = ?", (HANDBOOK,))]
    library.executemany("INSERT INTO chunk_concepts VALUES (?, ?, 1, 0.5, 0.5)", [(c, FLOT) for c in chunks])
    assert pages(library, FLOT, HANDBOOK) == (1, PAGES)          # not pp. 1-100
    library.executemany("DELETE FROM chunk_concepts WHERE chunk_id = ? AND concept_id = ?",
                        [(c, FLOT) for c in chunks[0:33:8]])     # pages 1, 9, 17, 25, 33: the start a bit thinner
    assert pages(library, FLOT, HANDBOOK) == (2, 41)             # nearly as dense as the densest: still the start


def test_ticks_given_override_the_stored_ones(library):
    q = queue(library, ticks={MPC: "skip", FC: None})
    assert _ids(q.open) == [FC, FLOT, MODEL] and _ids(q.skipped) == [MPC] and q.known == []


def test_top_limits_the_lookups_not_the_list(library):
    q = queue(library, top=1)
    assert _ids(q.open) == [MPC, FLOT, MODEL]
    assert q.open[0].book is not None and q.open[1].article is None


def _note(tmp_path):
    return tmp_path / "notes" / "reports" / "queue.md"


def _tick(path, label, mark):
    text = path.read_text(encoding="utf-8")
    line = next(x for x in text.splitlines() if x.startswith("- [") and f"[{label.capitalize()}]" in x)
    path.write_text(text.replace(line, f"- [{mark}]" + line[5:]), encoding="utf-8")


def test_note_ticks_are_stored_and_move_the_concept(library, tmp_path):
    export_reports(library, tmp_path / "notes")
    path = _note(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert "## Next" in text and "[Predictive Control](../books/" in text and "pp. 3–7" in text
    assert "## Known" in text and text.index("## Known") < text.index("[Fuel cell](../concepts/")
    _tick(path, "model predictive control", "x")
    _tick(path, "flotation", "-")
    _tick(path, "fuel cell", " ")                    # unticked in Known: back in the queue
    path.write_text(path.read_text(encoding="utf-8") + "\nmy own note\n", encoding="utf-8")
    export_reports(library, tmp_path / "notes")
    assert dict(library.execute("SELECT concept_id, verdict FROM concept_knowledge")) == {MPC: "known", FLOT: "skip"}
    text = path.read_text(encoding="utf-8")
    known, skipped = text.index("## Known"), text.index("## Not interested")
    assert known < text.index("[Model predictive control](") < skipped < text.index("[Flotation](")
    assert text.index("[Fuel cell](") < known and "- [x] [Model predictive control](" in text
    assert text.endswith("my own note\n") and text.count(MARKER) == 1
    assert export_reports(library, tmp_path / "notes").written == 0             # nothing changed


def test_ticks_are_read_by_their_link_when_lines_were_removed(library, tmp_path):
    export_reports(library, tmp_path / "notes")
    path = _note(tmp_path)
    lines = path.read_text(encoding="utf-8").split("\n")
    lines = [x for x in lines if "[Model](" not in x]                         # the owner deleted a line
    path.write_text("\n".join(lines), encoding="utf-8")
    _tick(path, "flotation", "x")
    names = {"Model predictive control": MPC, "Flotation": FLOT, "Fuel cell": FC}      # concept note names
    assert read_queue_ticks(path, lambda: names) == {MPC: None, FLOT: "known", FC: "known"}
    assert read_queue_ticks(tmp_path / "none.md") is None


def test_cli_queue_reads_the_note_without_storing(library, source_paths, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    vault = tmp_path / "notes"
    export_reports(library, vault)
    _tick(_note(tmp_path), "model predictive control", "x")
    assert cli.main(["queue", "--vault", str(vault)]) == 0
    out = capsys.readouterr().out
    assert "flotation" in out and not re.search(r"^\s+1\s+model predictive control", out, re.M)
    assert "1 not yet stored" in out
    assert dict(library.execute("SELECT concept_id, verdict FROM concept_knowledge")) == {FC: "known"}
    assert cli.main(["queue", "--vault", str(tmp_path / "empty")]) == 0
    out = capsys.readouterr().out
    assert "model predictive control" in out and "Predictive Control" in out and "pp. 3–7" in out
    assert "queue" not in cli.LOCKED_COMMANDS


def test_the_owner_table_survives_and_refuses_other_verdicts(library):
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        library.execute("INSERT INTO concept_knowledge VALUES (?, 'maybe', 'now')", (MPC,))


NAMES = {"Model predictive control": MPC, "Flotation": FLOT, "Fuel cell": FC, "Model": MODEL}   # concept note names


def test_ticks_survive_a_note_saved_with_a_bom(library, tmp_path):
    """An editor may save UTF-8 with a BOM: the ticks were dropped, then overwritten (review)."""
    export_reports(library, tmp_path / "notes")
    path = _note(tmp_path)
    _tick(path, "flotation", "x")
    path.write_bytes("\ufeff".encode("utf-8") + path.read_bytes())
    assert read_queue_ticks(path, lambda: NAMES)[FLOT] == "known"


def test_a_line_moved_by_an_edit_is_read_by_its_link(library, tmp_path):
    """One line deleted and one of the owner's added keep the count: by position,
    flotation's tick went to the next concept (review)."""
    export_reports(library, tmp_path / "notes")
    path = _note(tmp_path)
    _tick(path, "flotation", "x")
    lines = [x for x in path.read_text(encoding="utf-8").split("\n") if "[Model](" not in x]
    at = lines.index(next(x for x in lines if "[Model predictive control](" in x))
    lines.insert(at, "- [ ] get this book from the library")
    path.write_text("\n".join(lines), encoding="utf-8")
    assert read_queue_ticks(path, lambda: NAMES) == {MPC: None, FLOT: "known", FC: "known"}
