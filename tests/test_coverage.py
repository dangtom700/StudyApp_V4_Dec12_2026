"""Concept coverage report: where the library is thin (use/coverage.py, `studyapp coverage` / `reports`)."""
import csv
from urllib.parse import unquote

import pytest

from studyapp import cli
from studyapp.use.coverage import SUBSTANTIVE_CHUNKS, coverage
from studyapp.use.export_obsidian import MARKER
from studyapp.use.export_reports import export_reports

BOOK1, BOOK2, BOOK3, ART1, ART2 = "b1" * 32, "b2" * 32, "b3" * 32, "a1" * 32, "a2" * 32
COVERED, THIN, WIKI = 1, 2, 3          # well covered; high demand, no book; a Wikipedia concept


@pytest.fixture
def library(v4):
    for doc_id, kind, title in [(BOOK1, "book", "Fuel Cell Handbook"), (BOOK2, "book", "Control Basics"),
                                (BOOK3, "book", "Thermodynamics"), (ART1, "article", "PEMFC water"),
                                (ART2, "article", "Flotation of pyrite")]:
        v4.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
                   "VALUES (?, ?, ?, 'ok', 'pdf', 'now')", (doc_id, kind, title))
        for seq in range(6):
            v4.execute("INSERT INTO chunks(doc_id, seq, char_start, char_end, n_tokens) VALUES (?, ?, 0, 1, 1)",
                       (doc_id, seq))
    v4.executemany("INSERT INTO concepts VALUES (?, ?, ?, ?, 'active')",
                   [(COVERED, "pem fuel cell", "article", 3), (THIN, "flotation", "article", 20),
                    (WIKI, "entropy", "wikipedia", 0), (4, "old idea", "article", 50)])
    v4.execute("UPDATE concepts SET status = 'rejected' WHERE concept_id = 4")
    v4.executemany("INSERT INTO concept_labels VALUES (?, ?, 'pref', 1)",
                   [(COVERED, "pem fuel cell"), (THIN, "flotation"), (WIKI, "entropy"), (4, "old idea")])
    rows = [  # doc, concept, n_chunks, origin
        (BOOK1, COVERED, 5, "inferred"),            # substantive book
        (BOOK2, COVERED, 1, "inferred"),            # a passing mention: counted, not substantive
        (BOOK3, COVERED, 0, "inferred"),            # via a narrower concept only
        (ART1, COVERED, 0, "author"),               # the author's keyword ...
        (ART1, COVERED, 4, "inferred"),             # ... and tagged too: one article
        (ART2, THIN, 0, "author"),                  # known only from its own keyword article
        (BOOK3, WIKI, 6, "inferred"), (BOOK1, WIKI, SUBSTANTIVE_CHUNKS, "inferred"), (ART1, WIKI, 4, "inferred"),
    ]
    v4.executemany("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 0.5, ?, ?)",
                   [(d, c, n, o) for d, c, n, o in rows])
    chunk = lambda doc, seq: v4.execute("SELECT chunk_id FROM chunks WHERE doc_id = ? AND seq = ?",  # noqa: E731
                                        (doc, seq)).fetchone()[0]
    v4.executemany("INSERT INTO chunk_concepts VALUES (?, ?, 1, 0.5, 0.5)",
                   [(chunk(BOOK1, s), COVERED) for s in range(5)] + [(chunk(BOOK2, 0), COVERED)]
                   + [(chunk(ART1, s), COVERED) for s in range(4)] + [(chunk(BOOK3, s), WIKI) for s in range(6)])
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, doc_id, score, is_primary) "
               "VALUES (?, 'A PEM fuel cell is a fuel cell with a polymer membrane.', 'mined', ?, 0.8, 1)",
               (COVERED, BOOK1))
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, doc_id, score, is_primary) "
               "VALUES (?, 'Flotation is used.', 'mined', ?, 0.05, 0)", (THIN, ART2))      # weak
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, url, score, is_primary) "
               "VALUES (?, 'Entropy is a measure of disorder.', 'wikipedia', 'https://en.wikipedia.org/wiki/Entropy', 1.0, 1)",
               (WIKI,))
    v4.commit()
    return v4


def _by_id(conn):
    return {c.concept_id: c for c in coverage(conn)}


def test_counts_documents_per_kind_and_substantive_ones(library):
    c = _by_id(library)[COVERED]
    assert (c.books, c.articles) == (3, 1)                 # an article with two rows counts once
    assert (c.sub_books, c.sub_articles) == (1, 1)         # a passing mention or an inherited tag isn't substantive
    assert c.chunks == 10
    assert c.demand == 3
    assert (c.definition, c.mined_score) == ("mined", 0.8)


def test_only_active_concepts(library):
    assert set(_by_id(library)) == {COVERED, THIN, WIKI}


def test_owner_rejection_removes_the_document(library):
    library.execute("INSERT INTO tag_review VALUES (?, ?, 'reject', 'now')", (BOOK1, COVERED))
    c = _by_id(library)[COVERED]
    assert (c.books, c.sub_books) == (2, 0)


def test_owner_acceptance_adds_a_substantive_document(library):
    library.execute("INSERT INTO tag_review VALUES (?, ?, 'accept', 'now')", (BOOK2, THIN))
    c = _by_id(library)[THIN]
    assert (c.books, c.sub_books) == (1, 1)


def test_an_inherited_tag_is_substantive_when_a_narrower_concept_is(library):
    """A book that treats PEMFC (narrower, two levels down) substantively covers
    the broad concept it inherited the tag for; a passing mention doesn't."""
    library.executemany("INSERT INTO concepts VALUES (?, ?, 'article', 1, 'active')",
                        [(10, "fuel cell"), (11, "energy conversion"), (12, "unrelated")])
    library.executemany("INSERT INTO concept_relations VALUES (?, ?, 'broader', NULL)",
                        [(COVERED, 10), (10, 11), (11, COVERED)])           # a cycle must not hang it
    library.executemany("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 0.3, 0, 'inferred')",
                        [(BOOK1, 11), (BOOK2, 11), (BOOK3, 12)])
    by = _by_id(library)
    assert (by[11].books, by[11].sub_books) == (2, 1)       # BOOK1: substantive for PEMFC; BOOK2 only mentions it
    assert by[12].sub_books == 0


def test_flags(library):
    by = _by_id(library)
    assert by[COVERED].flags == ("few-sources",)                    # one book, one article
    assert set(by[THIN].flags) == {"no-definition", "no-book", "few-sources"}   # only a weak mined definition
    assert set(by[WIKI].flags) == {"wiki-only"}                     # three substantive documents


def test_wiki_only_when_the_mined_definition_is_weak(library):
    library.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, url, score, is_primary) "
                    "VALUES (?, 'Froth flotation separates minerals.', 'wikipedia', 'u', 1.0, 1)", (THIN,))
    flags = _by_id(library)[THIN].flags
    assert "wiki-only" in flags and "no-definition" not in flags


def test_high_demand_without_books_ranks_first(library):
    ranked = coverage(library)
    assert ranked[0].concept_id == THIN
    assert ranked[0].gap > _by_id(library)[COVERED].gap


def _concept_links(text: str) -> set[str]:
    import re
    return {unquote(m) for m in re.findall(r"\]\(\.\./concepts/([^)]+)\.md\)", text)}


def test_report_note_links_concept_notes_and_keeps_owner_text(library, tmp_path):
    vault = tmp_path / "notes"
    res = export_reports(library, vault)
    note = vault / "reports" / "coverage.md"
    text = note.read_text(encoding="utf-8")
    assert {"Flotation", "Pem fuel cell", "entropy"} <= _concept_links(text)
    assert text.index("Flotation") < text.index("Pem fuel cell")            # thinnest first
    assert (vault / "reports" / "INDEX.md").exists()
    assert res.written == 5 and MARKER in text            # coverage, acquisitions, trends, queue, index

    note.write_text(text + "\nmy plan: buy a flotation book\n", encoding="utf-8")
    res = export_reports(library, vault)
    assert res.unchanged == 5 and res.written == 0                         # nothing changed: nothing rewritten
    assert note.read_text(encoding="utf-8").endswith("my plan: buy a flotation book\n")


def test_report_never_overwrites_an_owner_file(library, tmp_path):
    reports = tmp_path / "notes" / "reports"
    reports.mkdir(parents=True)
    (reports / "coverage.md").write_text("mine", encoding="utf-8")
    res = export_reports(library, tmp_path / "notes")
    assert (reports / "coverage.md").read_text(encoding="utf-8") == "mine"
    assert res.skipped == [reports / "coverage.md"]


def test_cli_coverage_prints_and_writes_csv(library, source_paths, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    assert cli.main(["coverage", "--top", "2"]) == 0
    out = capsys.readouterr().out
    assert "flotation" in out.lower() and "entropy" not in out          # only the top 2
    assert cli.main(["coverage", "--flag", "wiki-only"]) == 0
    out = capsys.readouterr().out
    assert "entropy" in out and "flotation" not in out.lower()
    target = tmp_path / "cov.csv"
    assert cli.main(["coverage", "--csv", str(target)]) == 0
    with open(target, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3 and rows[0]["label"] == "flotation"


def test_cli_reports_writes_the_vault(library, source_paths, monkeypatch, tmp_path):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    assert cli.main(["reports", "--vault", str(tmp_path / "v")]) == 0
    assert (tmp_path / "v" / "reports" / "coverage.md").exists()
    assert "reports" in cli.LOCKED_COMMANDS and "coverage" not in cli.LOCKED_COMMANDS
