"""M4: full-text search, concept pages, recommendations, Obsidian export."""
import hashlib
import re
from pathlib import Path
from urllib.parse import unquote

import numpy as np
import pytest
import scipy.sparse as sp

from studyapp.corpus.fts import build_fts
from studyapp.use.concepts import concept_documents
from studyapp.use.display import display_title
from studyapp.use.export_obsidian import MARKER, export_vault, safe_name
from studyapp.use.query import Index
from studyapp.index.related import build_related
from studyapp.use.recommend import NoRecommendations, recommend
from studyapp.use.search import fts_query, search

BOOK_FC, BOOK_CTRL, ART_FC, ART_REF = "b1" * 32, "b2" * 32, "a1" * 32, "a2" * 32

FC_PAGE = ("Water management in the proton exchange membrane fuel cell decides its lifetime. "
           "Membrane hydration must stay high while cathode flooding is avoided. ")
CTRL_PAGE = "Model predictive control solves an optimization problem over a receding horizon at every step. "
REFS = "".join(f"[{i}] A. Author, B. Author, Membrane fuel cell water management, J. Power Sources 12 (2019) 1-9. "
               f"doi 10.1016/j.x.{i}. et al. " for i in range(40))


def _doc(conn, doc_id, kind, title, pages, doi=None):
    text = "\f".join(pages)
    conn.execute("INSERT INTO documents(doc_id, kind, title, doi, text_status, text_source, ingested_at) "
                 "VALUES (?, ?, ?, ?, 'ok', 'pdf', 'now')", (doc_id, kind, title, doi))
    conn.execute("INSERT OR REPLACE INTO doc_text VALUES (?,?,?)",
                 (doc_id, hashlib.sha256(text.encode()).hexdigest(), text))
    pos = 0
    for seq, page in enumerate(pages):
        conn.execute("INSERT INTO chunks(doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
                     "VALUES (?,?,?,?,?,?,?)", (doc_id, seq, pos, pos + len(page), seq + 1, seq + 1, len(page.split())))
        pos += len(page) + 1


def _rechunk(conn, doc_id, when):
    """What re-extraction of unchanged text does: the same chunks under new ids."""
    rows = conn.execute("SELECT seq, char_start, char_end, page_start, page_end, n_tokens FROM chunks "
                        "WHERE doc_id = ? ORDER BY seq", (doc_id,)).fetchall()
    top = conn.execute("SELECT max(chunk_id) FROM chunks").fetchone()[0]
    conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
    conn.executemany("INSERT INTO chunks(chunk_id, doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
                     "VALUES (?,?,?,?,?,?,?,?)", [(top + 1 + i, doc_id, *r) for i, r in enumerate(rows)])
    conn.execute("UPDATE documents SET ingested_at = ? WHERE doc_id = ?", (when, doc_id))
    conn.commit()


def _chunk(conn, doc_id, seq):
    return conn.execute("SELECT chunk_id FROM chunks WHERE doc_id = ? AND seq = ?", (doc_id, seq)).fetchone()[0]


@pytest.fixture
def library(v4):
    _doc(v4, BOOK_FC, "book", "Fuel Cell Handbook", ["Preface and thanks. " * 20, CTRL_PAGE * 3, FC_PAGE * 4])
    _doc(v4, BOOK_CTRL, "book", "Predictive Control", [CTRL_PAGE * 5, CTRL_PAGE * 4])
    _doc(v4, ART_FC, "article", "Water-management-in-PEM-fuel-cells-a-review-of-the-recent-literat_2021_Journal-of-Pow",
         [FC_PAGE * 3, FC_PAGE * 2], doi="10.1016/j.jpowsour.2021.1")
    _doc(v4, ART_REF, "article", "Battery-ageing_2020_Energy", ["Battery ageing and capacity fade. " * 30, REFS],
         doi="10.1016/j.est.2020.2")
    v4.execute("INSERT INTO article_meta(doc_id, journal, year) VALUES (?, 'J. Power Sources', 2021)", (ART_FC,))
    v4.execute("INSERT INTO article_meta(doc_id, journal, year) VALUES (?, 'J. Energy Storage', 2020)", (ART_REF,))
    concepts = [(1, "pem fuel cell", "article", 3), (2, "model predictive control", "article", 2),
                (3, "fuel cell", "article", 5), (4, "water management", "article", 1)]
    v4.executemany("INSERT INTO concepts VALUES (?, ?, ?, ?, 'active')", concepts)
    v4.executemany("INSERT INTO concept_labels VALUES (?, ?, ?, ?)",
                   [(1, "pem fuel cell", "pref", 3), (1, "pemfc", "acronym", 2), (1, "proton exchange membrane fuel cell", "alt", 1),
                    (2, "model predictive control", "pref", 2), (2, "mpc", "acronym", 2),
                    (3, "fuel cell", "pref", 5), (4, "water management", "pref", 1)])
    v4.execute("INSERT INTO concept_relations VALUES (1, 3, 'broader', NULL)")
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, doc_id, page_no, score, is_primary) "
               "VALUES (1, 'A PEM fuel cell is a fuel cell with a polymer membrane.', 'mined', ?, 3, 0.8, 1)", (BOOK_FC,))
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, url, score, is_primary) "
               "VALUES (2, 'Model predictive control is an advanced method of process control.', 'wikipedia', "
               "'https://en.wikipedia.org/wiki/Model_predictive_control', 1.0, 1)")
    tags = [(BOOK_FC, 1, 2.0, 0.3, 1, 2, "inferred"), (BOOK_FC, 2, 1.0, 0.3, 1, 1, "inferred"),
            (BOOK_FC, 3, 1.0, None, 0, 2, "inferred"),
            (BOOK_CTRL, 2, 3.0, 1.0, 2, 0, "inferred"),
            (ART_FC, 1, 1.0, None, None, None, "author"), (ART_FC, 4, 1.0, None, None, None, "author"),
            (ART_FC, 1, 2.5, 1.0, 2, 0, "inferred")]
    v4.executemany("INSERT INTO doc_concepts VALUES (?, ?, ?, ?, ?, ?, ?)", tags)
    v4.executemany("INSERT INTO chunk_concepts VALUES (?, ?, 1, 0.3, 1.0)",
                   [(_chunk(v4, BOOK_FC, 2), 1), (_chunk(v4, BOOK_FC, 1), 2), (_chunk(v4, ART_FC, 0), 1),
                    (_chunk(v4, ART_FC, 1), 1), (_chunk(v4, BOOK_CTRL, 0), 2)])
    v4.execute("INSERT INTO citations VALUES (?, '10.1016/j.jpowsour.2021.1', 'Water management review')", (ART_REF,))
    v4.commit()
    return v4


# --- names ---------------------------------------------------------------------

def test_display_title_cleans_download_names_only():
    assert display_title("Hybrid-control-of-a-parallel-platform-based-on-pneumatic-a_2013_Control-Engi") == \
        "Hybrid control of a parallel platform based on pneumatic a…"
    assert display_title("PEMFC-review_2019_IJHE") == "PEMFC review"
    assert display_title("Temperature Measurement") == "Temperature Measurement"
    assert display_title("Proton Exchange Membrane Fuel Cells_26_09_13_14_06_15 (1)") == "Proton Exchange Membrane Fuel Cells"
    assert display_title(None, "abcdef1234567890") == "abcdef123456"


def test_safe_name():
    assert safe_name('Fuel cells: a "review" [2nd ed.] / part #1.') == "Fuel cells a review 2nd ed. part 1"
    assert safe_name("CON") == "CON_" and safe_name("...") == "untitled"


# --- search ----------------------------------------------------------------------

def test_fts_query_quotes_plain_words_and_passes_syntax_through():
    assert fts_query("PEM-fuel cell") == '"PEM" "fuel" "cell"'
    assert fts_query('"fuel cell" water') == '"fuel cell" "water"'
    assert fts_query("membrane NEAR flooding") == "membrane NEAR flooding"
    assert fts_query("pem*") == "pem*"


def test_fts_is_incremental_and_purges_reingested_chunks(library):
    r = build_fts(library)
    assert r.indexed == 4 and r.chunks == 9
    assert build_fts(library).unchanged == 4 and build_fts(library).indexed == 0
    # Re-ingest one document: its chunks get new ids, the old rows must go.
    library.execute("DELETE FROM chunks WHERE doc_id = ?", (BOOK_CTRL,))
    library.execute("DELETE FROM documents WHERE doc_id = ?", (BOOK_CTRL,))
    _doc(library, BOOK_CTRL, "book", "Predictive Control", ["Receding horizon optimization. " * 30])
    library.commit()
    r = build_fts(library)
    assert r.purged == 2 and r.indexed == 1
    assert library.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == 8


def test_fts_reindexes_a_reextracted_document_with_unchanged_text(library):
    build_fts(library)
    _rechunk(library, BOOK_CTRL, "later")           # same text, new chunk ids
    r = build_fts(library)
    assert (r.purged, r.indexed, r.unchanged) == (2, 1, 3)
    assert {h.doc_id for h in search(library, "receding horizon", kind="book").hits} == {BOOK_FC, BOOK_CTRL}


def test_v11_stamps_old_markers_with_ingested_at():
    import sqlite3

    from studyapp import db
    conn = sqlite3.connect(":memory:")
    for script in db.MIGRATIONS[:10]:
        conn.executescript(script)
    conn.execute("PRAGMA user_version = 10")
    conn.execute("INSERT INTO documents(doc_id, kind, text_status, text_source, ingested_at) "
                 "VALUES ('d', 'book', 'ok', 'pdf', '2026-12-04T10:00')")
    sha = "f" * 64
    conn.executemany("INSERT INTO stage_state VALUES ('d', ?, ?)",
                     [("fts", f"{sha}/v1"), ("tags", f"{sha}/abc"), ("meta", sha)])
    db.migrate(conn)
    got = dict(conn.execute("SELECT stage, text_sha256 FROM stage_state"))
    assert got == {"fts": f"{sha}@2026-12-04T10:00/v1", "tags": f"{sha}@2026-12-04T10:00/abc", "meta": sha}


def test_search_best_page_snippet_and_reference_demotion(library):
    build_fts(library)
    r = search(library, "membrane water management")
    assert [h.doc_id for h in r.hits][:2] == [ART_FC, BOOK_FC] or [h.doc_id for h in r.hits][:2] == [BOOK_FC, ART_FC]
    book = next(h for h in r.hits if h.doc_id == BOOK_FC)
    assert book.page == 3 and "Water management" in book.snippet
    refs = next(h for h in r.hits if h.doc_id == ART_REF)
    assert refs.in_references and r.hits[-1] is refs            # cites the words, after the real matches
    assert {label for _, label, _ in r.facets} >= {"pem fuel cell"}


def test_search_filters(library):
    build_fts(library)
    assert {h.doc_id for h in search(library, "membrane", kind="book").hits} == {BOOK_FC}
    assert {h.doc_id for h in search(library, "membrane", year_from=2021).hits} == {ART_FC}
    assert {h.doc_id for h in search(library, "receding horizon", concept_id=2).hits} == {BOOK_FC, BOOK_CTRL}
    assert search(library, "membrane: water").hits                # looks like a column filter: plain words
    assert not search(library, "zeppelin").hits


def test_search_filters_run_before_the_cap(library, monkeypatch):
    import studyapp.use.search as search_mod
    build_fts(library)
    monkeypatch.setattr(search_mod, "MAX_CHUNKS", 2)
    # Unfiltered, the two best "receding horizon" chunks may both be from one book;
    # filtered in SQL, it is found anyway.
    r = search(library, "receding horizon", concept_id=2)
    assert {h.doc_id for h in r.hits} == {BOOK_FC, BOOK_CTRL} and r.capped
    assert search(library, "membrane", concept_id=4).hits == []    # tagged nowhere


# --- concept pages ------------------------------------------------------------------

def test_concept_documents_apply_owner_verdicts(library):
    assert [d.doc_id for d in concept_documents(library, 1, "article")] == [ART_FC]
    assert concept_documents(library, 1, "article")[0].origin == "author"
    fc = concept_documents(library, 3, "book")
    assert fc[0].via_narrower                                      # inherited from PEMFC, no chunk of its own
    library.execute("INSERT INTO tag_review VALUES (?, 1, 'reject', 'now')", (BOOK_FC,))
    library.execute("INSERT INTO tag_review VALUES (?, 1, 'accept', 'now')", (BOOK_CTRL,))
    assert [(d.doc_id, d.origin) for d in concept_documents(library, 1, "book")] == [(BOOK_CTRL, "owner")]


# --- recommendations -----------------------------------------------------------------

def _index(rows: dict[str, list[float]]) -> Index:
    ids = list(rows)
    m = np.array([rows[d] for d in ids], dtype=float)
    m /= np.linalg.norm(m, axis=1, keepdims=True)
    return Index(sp.csr_matrix(m), np.ones(m.shape[1]), [f"s{i}" for i in range(m.shape[1])],
                 {f"s{i}": i for i in range(m.shape[1])}, ids)


def test_recommend_reads_stored_candidates_explains_and_skips(library):
    dup = "d1" * 32
    _doc(library, dup, "book", "Fuel Cell Handbook (copy)", [FC_PAGE])
    library.commit()
    index = _index({BOOK_FC: [1, 1, 0, 0], ART_FC: [1, 0.2, 0, 0], BOOK_CTRL: [0, 1, 0, 0],
                    ART_REF: [0, 0, 1, 0], dup: [1, 1, 0, 0.01]})
    with pytest.raises(NoRecommendations):                       # `studyapp related` hasn't run
        recommend(library, BOOK_FC)
    build_related(library, index, min_score=0.0)
    r = recommend(library, BOOK_FC)
    assert [d for d, _, _ in r.duplicates] == [dup]                 # near-copy: listed apart
    ids = [x.doc_id for x in r.recs]
    assert dup not in ids and ART_REF not in ids                   # nothing shared
    art = next(x for x in r.recs if x.doc_id == ART_FC)
    assert art.shared == ["pem fuel cell"] and art.text > 0
    ctrl = next(x for x in r.recs if x.doc_id == BOOK_CTRL)
    assert ctrl.shared == ["model predictive control"]
    assert recommend(library, ART_REF).recs[0].citation == "the seed cites it"

    library.execute("INSERT INTO user_meta(doc_id, read_status) VALUES (?, 'read')", (ART_FC,))
    assert ART_FC not in [x.doc_id for x in recommend(library, BOOK_FC).recs]
    assert ART_FC in [x.doc_id for x in recommend(library, BOOK_FC, include_read=True).recs]
    assert [x.kind for x in recommend(library, BOOK_FC, kind="book").recs] == ["book"]
    build_related(library, index)                                  # the real floor: a citation alone (0.15) is too weak
    assert recommend(library, ART_REF).recs == []


# --- Obsidian export -------------------------------------------------------------------

_LINK_RE = re.compile(r"\]\(([^)\s]+\.md)\)")


def _broken_links(vault: Path) -> list[str]:
    bad = []
    for note in vault.rglob("*.md"):
        for target in _LINK_RE.findall(note.read_text(encoding="utf-8")):
            if not (note.parent / unquote(target)).resolve().exists():
                bad.append(f"{note.relative_to(vault)} -> {target}")
    return bad


def test_export_writes_linked_notes(library, tmp_path):
    vault = tmp_path / "notes"
    r = export_vault(library, vault, pdf_dirs={"article": tmp_path / "articles"})
    assert r.notes == {"concepts": 4, "books": 2, "articles": 2}
    assert _broken_links(vault) == []
    pem = (vault / "concepts" / "Pem fuel cell.md").read_text(encoding="utf-8")
    assert 'aliases: ["PEMFC", "proton exchange membrane fuel cell"]' in pem
    assert "> A PEM fuel cell is a fuel cell with a polymer membrane." in pem
    assert "[Fuel Cell Handbook](../books/Fuel%20Cell%20Handbook.md), p. 3" in pem
    assert "Broader: [Fuel cell](../concepts/Fuel%20cell.md)" in pem
    art = (vault / "articles" / "Water management in PEM fuel cells a review of the recent literat….md").read_text(encoding="utf-8")
    assert "## Author keywords" in art and "[PDF](file:" in art and "## Cited by (in your library)" in art
    assert "/articles/" + ART_FC in art
    book = (vault / "books" / "Fuel Cell Handbook.md").read_text(encoding="utf-8")
    assert "(from p. 3)" in book and "Fuel cell" not in book.split("## Concepts")[1]   # inherited tags left out
    assert (vault / ".obsidian" / "app.json").exists()
    assert "[Concepts](concepts/INDEX.md)" in (vault / "INDEX.md").read_text(encoding="utf-8")


def test_export_keeps_owner_text_and_rewrites_only_changes(library, tmp_path):
    vault = tmp_path / "notes"
    export_vault(library, vault)
    note = vault / "books" / "Predictive Control.md"
    note.write_text(note.read_text(encoding="utf-8") + "\nMy summary: chapter 3 is the useful one.\n", encoding="utf-8")
    again = export_vault(library, vault)
    assert again.written == 0 and again.unchanged > 0
    library.execute("UPDATE documents SET title = 'Predictive Control' WHERE doc_id = ?", (BOOK_FC,))   # a clash now
    library.commit()
    r = export_vault(library, vault)
    moved = vault / "books" / f"Predictive Control ({BOOK_CTRL[:8]}).md"    # the note follows its book
    assert (note, moved) in r.renamed and not note.exists()
    text = moved.read_text(encoding="utf-8")
    assert text.count(MARKER) == 1 and text.endswith("\nMy summary: chapter 3 is the useful one.\n")


def test_export_name_clashes_and_prune(library, tmp_path):
    vault = tmp_path / "notes"
    library.execute("UPDATE documents SET title = 'Predictive Control' WHERE doc_id = ?", (BOOK_FC,))
    library.commit()
    export_vault(library, vault)
    names = sorted(p.name for p in (vault / "books").glob("Predictive*.md"))
    assert names == sorted([f"Predictive Control ({BOOK_FC[:8]}).md", f"Predictive Control ({BOOK_CTRL[:8]}).md"])
    assert _broken_links(vault) == []

    # A removed document: its note is stale; kept while the owner wrote in it.
    written = vault / "books" / f"Predictive Control ({BOOK_CTRL[:8]}).md"
    written.write_text(written.read_text(encoding="utf-8") + "\nkeep me\n", encoding="utf-8")
    mine = vault / "books" / "My own reading list.md"
    mine.write_text("# list\n", encoding="utf-8")
    library.execute("DELETE FROM documents WHERE doc_id IN (?, ?)", (BOOK_FC, BOOK_CTRL))
    library.commit()
    r = export_vault(library, vault, prune=True)
    assert written.exists() and mine.exists()
    assert written in r.stale and mine in r.stale
    assert not (vault / "books" / f"Predictive Control ({BOOK_FC[:8]}).md").exists()
    # the other book's note, and the concept only it was tagged with
    assert sorted(p.name for p in r.pruned) == ["Fuel cell.md", f"Predictive Control ({BOOK_FC[:8]}).md"]


def test_cli_turns_a_quoted_group_into_a_phrase():
    from studyapp.cli import _search_text
    assert _search_text(["cathode flooding", "model"]) == '"cathode flooding" model'
    assert _search_text(["pem*", "OR", "sofc"]) == "pem* OR sofc"
    assert _search_text(['"already quoted" here']) == '"already quoted" here'


def test_export_links_the_pdf_where_it_is(library, tmp_path):
    books, archive = tmp_path / "incoming", tmp_path / "archive"
    books.mkdir()
    archive.mkdir()
    (books / f"{BOOK_FC}.pdf").write_bytes(b"%PDF")      # not moved to the archive yet
    vault = tmp_path / "notes"
    export_vault(library, vault, pdf_dirs={"book": [books, archive]})
    fc = (vault / "books" / "Fuel Cell Handbook.md").read_text(encoding="utf-8")
    ctrl = (vault / "books" / "Predictive Control.md").read_text(encoding="utf-8")
    assert (books / f"{BOOK_FC}.pdf").absolute().as_uri() in fc
    assert (archive / f"{BOOK_CTRL}.pdf").absolute().as_uri() in ctrl     # in neither: the archive drive


def test_the_pdf_link_follows_the_folder_not_the_kind(library, tmp_path):
    """A long PDF in articles/ is a book, a short paper in books/ an article."""
    articles, books, archive = (tmp_path / n for n in ("articles", "books", "archive"))
    dirs = {"article": [articles], "book": [books, archive]}
    vault = tmp_path / "notes"
    export_vault(library, vault, pdf_dirs=dirs)
    library.execute("UPDATE documents SET source_path = 'articles/' || doc_id || '.pdf' WHERE doc_id = ?", (BOOK_FC,))
    library.execute("UPDATE documents SET source_path = 'books/' || doc_id || '.pdf', kind = 'article' WHERE doc_id = ?",
                    (BOOK_CTRL,))
    export_vault(library, vault, pdf_dirs=dirs)
    fc = (vault / "books" / "Fuel Cell Handbook.md").read_text(encoding="utf-8")
    ctrl = (vault / "articles" / "Predictive Control.md").read_text(encoding="utf-8")
    assert (articles / f"{BOOK_FC}.pdf").absolute().as_uri() in fc
    assert (archive / f"{BOOK_CTRL}.pdf").absolute().as_uri() in ctrl
    assert not (vault / "books" / "Predictive Control.md").exists()        # the note moved with the kind


def test_a_text_only_book_has_no_pdf_link(library, tmp_path):
    library.execute("UPDATE documents SET text_source = 'v2' WHERE doc_id = ?", (BOOK_FC,))
    archive = tmp_path / "archive"
    archive.mkdir()
    note = tmp_path / "notes" / "books" / "Fuel Cell Handbook.md"
    export_vault(library, tmp_path / "notes", pdf_dirs={"book": [archive]})
    assert "[PDF](" not in note.read_text(encoding="utf-8")
    assert "text only, no PDF" in note.read_text(encoding="utf-8")
    (archive / f"{BOOK_FC}.pdf").write_bytes(b"%PDF")          # the PDF turned up
    export_vault(library, tmp_path / "notes", pdf_dirs={"book": [archive]})
    assert "[PDF](" in note.read_text(encoding="utf-8")


def test_export_moves_a_renamed_note_with_the_owners_text(library, tmp_path, monkeypatch):
    import os
    vault = tmp_path / "notes"
    export_vault(library, vault)
    old = vault / "articles" / "Water management in PEM fuel cells a review of the recent literat….md"
    old.write_text(old.read_text(encoding="utf-8") + "\nmy notes on the review\n", encoding="utf-8")
    concept = vault / "concepts" / "Water management.md"
    concept.write_text(concept.read_text(encoding="utf-8") + "\nwater notes\n", encoding="utf-8")

    # A fuller title for the article; a change of case only for the concept.
    library.execute("UPDATE documents SET title = 'Water management in PEM fuel cells: a review' WHERE doc_id = ?", (ART_FC,))
    library.commit()
    from studyapp.use import export_obsidian
    orig = export_obsidian._load_concepts

    def load(conn):                                   # as if the authors' commonest spelling changed
        out = orig(conn)
        for c in out:
            if c.concept_id == 4:
                c.label = "Water Management"
        return out
    monkeypatch.setattr(export_obsidian, "_load_concepts", load)
    r = export_vault(library, vault, prune=True)
    new = vault / "articles" / "Water management in PEM fuel cells a review.md"
    assert new.read_text(encoding="utf-8").endswith("\nmy notes on the review\n")
    assert not old.exists() and r.stale == [] and len(r.renamed) == 2
    assert "Water Management.md" in os.listdir(vault / "concepts")       # the case on disk, not just the name
    assert "Water management.md" not in os.listdir(vault / "concepts")
    assert (vault / "concepts" / "Water Management.md").read_text(encoding="utf-8").endswith("\nwater notes\n")
    assert _broken_links(vault) == []
    assert export_vault(library, vault).renamed == []                     # settled


# --- book check (V2's labelled books, imported from the TSV) -------------------

def test_fuel_cell_books_import_and_check(library, tmp_path):
    from studyapp.index.evaluate import book_check, fuel_cell_concepts, import_fuel_cell_books
    tsv = tmp_path / "fc.tsv"
    tsv.write_text("sha256\tcategory\tfc_signal\ttitle\n"
                   f"{BOOK_FC.upper()}\tfuel-cell + control\t2500\tFuel Cell Handbook\n"
                   f"{BOOK_CTRL}\tcontrol\t\tPredictive Control\n"
                   f"{'c3' * 32}\tfuel-cell\t500\tA book not in the library\n", encoding="utf-8")
    assert import_fuel_cell_books(library, tsv) == 3
    assert import_fuel_cell_books(library, tsv) == 0                  # idempotent
    assert import_fuel_cell_books(library, None) == 0
    assert library.execute("SELECT fc_signal FROM fuel_cell_books WHERE doc_id = ?", (BOOK_CTRL,)).fetchone()[0] is None
    r = book_check(library, fuel_cell_concepts(library))
    assert (r.fuel_books, r.fuel_hits, r.control_books, r.control_false) == (1, 1, 1, 0)
    assert r.tiers[0] == (2000, None, 1, 1)                            # the untagged book is not counted
