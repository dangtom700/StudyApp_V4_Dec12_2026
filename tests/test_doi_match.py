"""DOIs not found on page 1: learned from a Crossref title match, or set by the owner
(corpus/doi_match.py, `studyapp crossref`, `studyapp meta --doi`)."""
import json
import sqlite3

import pytest
from test_pdf import DOI, _ingest, _make_pdf, _put, _words

from studyapp import cli
from studyapp.corpus import crossref
from studyapp.corpus.doi_match import doi_rows, doi_source, effective_doi, learn_dois, norm, parse_doi, set_owner_doi


def doi_of(conn, sha):
    return conn.execute("SELECT doi FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0]


def kind_of(conn, sha):
    return conn.execute("SELECT kind FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0]


# --- the table, the precedence, ingest --------------------------------------------

def test_schema_v18_has_doc_doi(v4):
    assert v4.execute("PRAGMA user_version").fetchone()[0] >= 18
    v4.execute("INSERT INTO doc_doi VALUES ('x', NULL, 'owner', NULL, 'now')")
    with pytest.raises(sqlite3.IntegrityError):
        v4.execute("INSERT INTO doc_doi VALUES ('y', NULL, 'crossref-title', NULL, 'now')")


@pytest.mark.parametrize("page1, row, expected", [
    ("10.1/page", None, "10.1/page"),
    (None, ("10.1/learned", "crossref-title"), "10.1/learned"),
    ("10.1/page", ("10.1/learned", "crossref-title"), "10.1/page"),     # page 1 beats a match
    ("10.1/page", ("10.1/mine", "owner"), "10.1/mine"),                 # the owner beats page 1
    ("10.1/page", (None, "owner"), None),                               # owner "none"
])
def test_effective_doi_precedence(page1, row, expected):
    assert effective_doi(page1, row) == expected


def test_reingest_keeps_learned_and_owner_dois(v4, source_paths):
    no_doi, _ = _put(source_paths.articles_dir, _make_pdf([_words("plain", 500)]))
    with_doi, _ = _put(source_paths.articles_dir, _make_pdf([f"doi:{DOI} " + _words("alpha", 500)]))
    _ingest(v4, source_paths)
    v4.execute("INSERT INTO doc_doi VALUES (?, '10.1023/a:1', 'crossref-title', 'T', 'now')", (no_doi,))
    v4.execute("INSERT INTO doc_doi VALUES (?, NULL, 'owner', NULL, 'now')", (with_doi,))
    v4.commit()
    _ingest(v4, source_paths, force=True)
    assert doi_of(v4, no_doi) == "10.1023/a:1"
    assert doi_of(v4, with_doi) is None and kind_of(v4, with_doi) == "article"


def test_a_doi_from_any_source_makes_a_long_file_an_article(v4, source_paths, monkeypatch):
    monkeypatch.setattr("studyapp.ingest.identity.BOOK_MIN_PAGES", 2)
    sha, _ = _put(source_paths.articles_dir, _make_pdf([_words("one", 300), _words("two", 300)]))
    _ingest(v4, source_paths)
    assert kind_of(v4, sha) == "book"
    v4.execute("INSERT INTO doc_doi VALUES (?, '10.1/mine', 'owner', NULL, 'now')", (sha,))
    v4.commit()
    _ingest(v4, source_paths, force=True)
    assert (kind_of(v4, sha), doi_of(v4, sha)) == ("article", "10.1/mine")


# --- the matcher ------------------------------------------------------------------

RF = "10.1023/a:1010933404324"
RF_DOC, OTHER_DOC, COPY_DOC = "r" * 64, "o" * 64, "c" * 64
PAGE = "Machine Learning, 45, 5–32, 2001\nc 2001 Kluwer\nRandom\nForests\nLEO BREIMAN\nStatistics Department"


def add_doc(conn, doc_id, page, title=None):
    conn.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
                 "VALUES (?, 'article', ?, 'ok', 'pdf', 'now')", (doc_id, title or f"doc {doc_id[:4]}"))
    conn.execute("INSERT INTO pages(doc_id, page_no, text) VALUES (?, 1, ?)", (doc_id, page))
    conn.commit()


def set_page(conn, doc_id, page):
    conn.execute("UPDATE pages SET text = ? WHERE doc_id = ? AND page_no = 1", (page, doc_id))
    conn.commit()


def add_record(conn, doi, title, authors, type_="journal-article"):
    conn.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) VALUES (?, 1, ?, ?, ?, 'now')",
                 (doi, title, type_, json.dumps(authors)))
    conn.commit()


def remove_record(conn, doi):
    conn.execute("DELETE FROM crossref_works WHERE doi = ?", (doi,))
    conn.commit()


@pytest.fixture
def lib(v4):
    add_doc(v4, RF_DOC, PAGE, "Random Forest - Lep Breiman")
    add_doc(v4, OTHER_DOC, "Some other paper\nA. Nobody\nAbstract")
    add_record(v4, RF, "Random Forests", ["Breiman, Leo"])
    return v4


def test_learns_a_title_split_over_two_lines_with_the_author(lib):
    r = learn_dois(lib)
    assert [(x.doc_id, x.doi, x.crossref_title) for x in r.learned] == [(RF_DOC, RF, "Random Forests")]
    assert r.learned[0].title == "Random Forest - Lep Breiman"
    assert doi_of(lib, RF_DOC) == RF and doi_of(lib, OTHER_DOC) is None
    assert lib.execute("SELECT source, evidence FROM doc_doi WHERE doc_id = ?", (RF_DOC,)).fetchone() == (
        "crossref-title", "Random Forests")


@pytest.mark.parametrize("page, case", [
    (PAGE.replace("LEO BREIMAN", "LEO SMITH"), "author missing"),
    (PAGE.replace("Random\nForests", "Random Forests and more"), "title only part of a line"),
    ("\n".join(f"line {i}" for i in range(40)) + "\n" + PAGE, "a short title past line 40"),
])
def test_no_match(lib, page, case):
    set_page(lib, RF_DOC, page)
    assert learn_dois(lib).learned == [], case


LONG, LONG_DOI = "Li-ion battery materials: present and future", "10.1016/j.mattod.2014.10.040"
BODY = "\n".join(f"line {i}" for i in range(60)) + "\n"


@pytest.mark.parametrize("page, case", [
    ("Li-ion battery materials: present and\nfuture\nNaoki Nitta1,3, Feixiang Wu1,2", "footnote digits on the surname"),
    (BODY + LONG + "\nNaoki Nitta", "below the body text, as some journals' PDFs order it"),
    ("Li-ion\nbattery\nmaterials:\npresent\nand\nfuture\nNaoki Nitta", "a line per word"),
])
def test_learns_a_long_title_anywhere_on_page_1(v4, page, case):
    add_record(v4, LONG_DOI, LONG, ["Nitta, Naoki"])
    add_doc(v4, RF_DOC, page)
    assert [x.doi for x in learn_dois(v4).learned] == [LONG_DOI], case


@pytest.mark.parametrize("page", [
    BODY + "as shown in " + LONG + "\nNaoki Nitta",           # part of a line
    BODY + LONG + "\nSomebody Else",                          # not its author
    BODY + "N. Nitta,\n" + LONG + "\nMater. Today\n18, 252\n2015\nA. Next",      # a reference: author first
])
def test_a_long_title_still_needs_whole_lines_and_the_author(v4, page):
    add_record(v4, LONG_DOI, LONG, ["Nitta, Naoki"])
    add_doc(v4, RF_DOC, page)
    assert learn_dois(v4).learned == []


def test_a_short_title_does_not_match_over_many_lines(v4):
    add_record(v4, "10.1/iot", "Internet Things Survey", ["Li, Shancang"])
    add_doc(v4, RF_DOC, "Internet\nThings\nSurvey\nS. Li")
    add_doc(v4, OTHER_DOC, BODY + "Internet Things Survey\nS. Li")
    assert [x.doc_id for x in learn_dois(v4).learned] == [RF_DOC]


def test_books_records_and_documents_with_a_doi_or_owner_row_are_skipped(lib):
    lib.execute("UPDATE crossref_works SET type = 'book' WHERE doi = ?", (RF,))
    assert learn_dois(lib).learned == []
    lib.execute("UPDATE crossref_works SET type = 'journal-article' WHERE doi = ?", (RF,))
    lib.execute("INSERT INTO doc_doi VALUES (?, NULL, 'owner', NULL, 'now')", (RF_DOC,))     # owner said none
    set_page(lib, OTHER_DOC, PAGE)
    lib.execute("UPDATE documents SET doi = '10.1/page' WHERE doc_id = ?", (OTHER_DOC,))     # same page, a page-1 DOI
    lib.commit()
    assert learn_dois(lib).learned == [] and doi_of(lib, OTHER_DOC) == "10.1/page" and doi_of(lib, RF_DOC) is None


def test_two_dois_for_one_document_is_ambiguous_one_doi_for_two_documents_applies_to_both(lib):
    add_record(lib, "10.1/rf2", "Random Forests", ["Breiman, Leo"])
    r = learn_dois(lib)
    assert r.ambiguous == [RF_DOC] and r.learned == [] and doi_of(lib, RF_DOC) is None
    remove_record(lib, "10.1/rf2")
    add_doc(lib, COPY_DOC, PAGE)
    assert sorted(x.doc_id for x in learn_dois(lib).learned) == sorted([RF_DOC, COPY_DOC])


def test_second_run_learns_nothing(lib):
    assert len(learn_dois(lib).learned) == 1
    assert learn_dois(lib).learned == []


def test_accents_ligatures_caps_and_markup(lib):
    assert norm("<i>E\ufb03cient</i> W\u00e4chter") == "efficient wachter"
    add_record(lib, "10.1/heur", "<i>Efficient</i> heuristic", ["W\u00e4chter, Andreas"])
    add_doc(lib, "a" * 64, "EFFICIENT\nHEURISTIC\nA. W\u00e4chter")
    add_doc(lib, "b" * 64, "e\ufb03cient\nheuristic\nA. Wachter")
    got = {x.doc_id: x.doi for x in learn_dois(lib).learned}
    assert got["a" * 64] == got["b" * 64] == "10.1/heur"


def test_cli_crossref_offline_still_learns(lib, source_paths, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    monkeypatch.setattr(crossref, "client", lambda **kw: pytest.fail("no client when offline"))
    assert cli.main(["crossref", "--offline"]) == 0
    out = capsys.readouterr().out
    assert "Random Forest - Lep Breiman" in out and RF in out and "1 DOI learned" in out


# --- the owner: meta --doi --------------------------------------------------------

@pytest.fixture
def ingested(v4, source_paths):
    sha, _ = _put(source_paths.articles_dir, _make_pdf([f"doi:{DOI} " + _words("alpha", 500)]))
    _ingest(v4, source_paths)
    return sha


def test_owner_doi_set_none_and_reset(v4, ingested):
    sha = ingested
    assert doi_source(v4, sha) == "page 1"
    r = set_owner_doi(v4, sha, "https://doi.org/10.1023/A:1010933404324")
    assert (r.doi, doi_of(v4, sha), doi_source(v4, sha)) == (RF, RF, "set by you")
    assert set_owner_doi(v4, sha, "none").doi is None and doi_of(v4, sha) is None
    assert doi_rows(v4)[sha] == (None, "owner") and doi_source(v4, sha) == "set by you"
    set_owner_doi(v4, sha, "reset")
    assert doi_of(v4, sha) == DOI and sha not in doi_rows(v4) and doi_source(v4, sha) == "page 1"


@pytest.mark.parametrize("value", ["10.1234/AbC", "doi:10.1234/AbC", "DOI: 10.1234/AbC.", "http://dx.doi.org/10.1234/AbC"])
def test_parse_doi_accepts_pasted_forms(value):
    assert parse_doi(value) == "10.1234/abc"


@pytest.mark.parametrize("value", ["not a doi", "10.1/x", "10.1234/abc and more", ""])
def test_parse_doi_refuses_junk(value):
    with pytest.raises(ValueError):
        parse_doi(value)


def test_owner_doi_warns_about_another_holder(v4, source_paths, ingested):
    b, _ = _put(source_paths.articles_dir, _make_pdf([_words("beta", 500)]))
    _ingest(v4, source_paths)
    assert set_owner_doi(v4, b, DOI.upper()).others == [ingested]
    assert doi_of(v4, b) == DOI.lower()                               # written anyway: a second copy?


def test_owner_doi_makes_an_articles_folder_book_an_article_but_none_never_makes_a_book(v4, source_paths, monkeypatch):
    monkeypatch.setattr("studyapp.ingest.identity.BOOK_MIN_PAGES", 2)
    sha, _ = _put(source_paths.articles_dir, _make_pdf([_words("one", 300), _words("two", 300)]))
    _ingest(v4, source_paths)
    assert kind_of(v4, sha) == "book"
    assert set_owner_doi(v4, sha, "10.1234/x").made_article and kind_of(v4, sha) == "article"
    assert not set_owner_doi(v4, sha, "none").made_article and kind_of(v4, sha) == "article"
    _ingest(v4, source_paths, force=True)
    assert kind_of(v4, sha) == "article"                              # none never makes it a book
    v4.execute("INSERT INTO documents(doc_id, kind, title, source_path, text_status, text_source, ingested_at) "
               "VALUES (?, 'book', 'A book', 'books/b.pdf', 'ok', 'pdf', 'now')", ("k" * 64,))
    assert not set_owner_doi(v4, "k" * 64, "10.1234/book").made_article and kind_of(v4, "k" * 64) == "book"


def test_cli_meta_doi(v4, source_paths, ingested, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    assert cli.main(["meta", ingested[:12], "--doi", "10.1234/x"]) == 0
    assert "doi: 10.1234/x (set by you)" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="not a DOI"):
        cli.main(["meta", ingested[:12], "--doi", "junk"])
    assert doi_of(v4, ingested) == "10.1234/x"                        # nothing written
    assert cli.main(["meta", ingested[:12], "--doi", "none"]) == 0
    assert "doi: none (set by you)" in capsys.readouterr().out


# --- review fixes -------------------------------------------------------------------

def test_an_owner_doi_set_while_ingest_runs_is_kept(v4, source_paths, monkeypatch):
    """meta takes no run lock: an owner DOI set mid-run must not be overwritten from a stale snapshot."""
    import studyapp.ingest.pdf as pdf

    sha, _ = _put(source_paths.articles_dir, _make_pdf([_words("plain", 500)]))
    _ingest(v4, source_paths)
    real = pdf._extract_all

    def racing(*args, **kw):
        for ex in real(*args, **kw):
            set_owner_doi(v4, sha, "10.1234/late")            # the owner, while the file is being extracted
            yield ex

    monkeypatch.setattr(pdf, "_extract_all", racing)
    _ingest(v4, source_paths, force=True)
    assert doi_of(v4, sha) == "10.1234/late"


def test_formula_and_entity_titles_match(lib):
    assert norm("Reduction of CO<sub>2</sub> &amp; H<sub>2</sub>O") == norm("Reduction of CO₂ & H2O") == "reduction of co2 h2o"
    add_record(lib, "10.1/co2", "Electroreduction of CO<sub>2</sub> to fuels", ["Kuhl, Kendra"])
    add_doc(lib, "e" * 64, "Energy Environ. Sci.\nElectroreduction of CO2\nto fuels\nK. P. Kuhl")
    assert {x.doc_id: x.doi for x in learn_dois(lib).learned}["e" * 64] == "10.1/co2"


def test_cli_crossref_names_ambiguous_documents(lib, source_paths, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    add_record(lib, "10.1/rf2", "Random Forests", ["Breiman, Leo"])
    assert cli.main(["crossref", "--offline"]) == 0
    out = capsys.readouterr().out
    assert "ambiguous: Random Forest - Lep Breiman" in out and RF_DOC[:12] in out


# --- page-1 DOIs read again (a rule added after the document was ingested) ----------

def test_ingest_gives_an_arxiv_pdf_its_arxiv_doi(v4, source_paths):
    sha, _ = _put(source_paths.articles_dir, _make_pdf(["arXiv:1706.03762v7 [cs.CL] 2 Aug 2023 " + _words("w", 500)]))
    _ingest(v4, source_paths)
    assert doi_of(v4, sha) == "10.48550/arxiv.1706.03762"


ARXIV_DOC, BROKEN_DOC = "x" * 64, "k" * 64


def test_learn_dois_reads_page_1_again_with_todays_rules(lib):
    add_doc(lib, ARXIV_DOC, "Attention Is All You Need\narXiv:1706.03762v7  [cs.CL]  2 Aug 2023\nA. Vaswani")
    add_doc(lib, BROKEN_DOC, "Control-Oriented Modeling\n@DOI: 10.1115/1.1648308#\nIntroduction")
    lib.execute("UPDATE documents SET doi = '10.1115/1.1648308#' WHERE doc_id = ?", (BROKEN_DOC,))
    lib.commit()
    r = learn_dois(lib)
    assert {(x.doc_id, x.old, x.doi) for x in r.reread} == {
        (ARXIV_DOC, None, "10.48550/arxiv.1706.03762"), (BROKEN_DOC, "10.1115/1.1648308#", "10.1115/1.1648308")}
    assert doi_of(lib, ARXIV_DOC) == "10.48550/arxiv.1706.03762" and doi_of(lib, BROKEN_DOC) == "10.1115/1.1648308"
    assert learn_dois(lib).reread == []                                  # once


def test_reread_drops_a_control_character_stored_with_a_page_1_doi(lib):
    add_doc(lib, BROKEN_DOC, "The PRISMA 2020 statement\ndoi:10.1136/bmj.n71\x08\nPage MJ")
    lib.execute("UPDATE documents SET doi = ? WHERE doc_id = ?", ("10.1136/bmj.n71\x08", BROKEN_DOC))
    lib.commit()
    assert [(x.old, x.doi) for x in learn_dois(lib).reread] == [("10.1136/bmj.n71\x08", "10.1136/bmj.n71")]
    assert doi_of(lib, BROKEN_DOC) == "10.1136/bmj.n71"


def test_cli_crossref_shows_control_characters_escaped(lib, source_paths, monkeypatch, capsys):
    """The terminal ran the backspace in '10.1136/bmj.n71\\x08': the line read 'bmj.n7 -> bmj.n71' (2026-12-23)."""
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    add_doc(lib, BROKEN_DOC, "The PRISMA 2020 statement\ndoi:10.1136/bmj.n71\x08\nPage MJ")
    lib.execute("UPDATE documents SET doi = ? WHERE doc_id = ?", ("10.1136/bmj.n71\x08", BROKEN_DOC))
    lib.commit()
    assert cli.main(["crossref", "--offline"]) == 0
    out = capsys.readouterr().out
    assert "10.1136/bmj.n71\\x08 -> 10.1136/bmj.n71" in out and "\x08" not in out


def test_reread_leaves_owner_dois_and_good_page_1_dois_alone(lib):
    add_doc(lib, ARXIV_DOC, "arXiv:1706.03762v7 [cs.CL]")
    lib.execute("INSERT INTO doc_doi VALUES (?, NULL, 'owner', NULL, 'now')", (ARXIV_DOC,))     # owner: no DOI
    add_doc(lib, BROKEN_DOC, "doi:10.1016/j.x.2024.1\narXiv:1706.03762v7 [cs.CL]")
    lib.execute("UPDATE documents SET doi = '10.1016/j.x.2024.1' WHERE doc_id = ?", (BROKEN_DOC,))
    lib.commit()
    assert learn_dois(lib).reread == []
    assert doi_of(lib, ARXIV_DOC) is None and doi_of(lib, BROKEN_DOC) == "10.1016/j.x.2024.1"


@pytest.mark.parametrize("stored", ["10.1016/j.x.2024.1", "10.48550/arXiv.2310.01728"])   # the original's; a reference's
def test_reread_gives_a_notice_its_own_doi(lib, stored):
    add_doc(lib, BROKEN_DOC, "Corrigendum to X\nhttps://doi.org/10.48550/arXiv.2310.01728.\nDOI of original article: https://doi.org/10.1016/j.x.2024.1.\n"
                             "https://doi.org/10.1016/j.x.2025.2\nReceived")
    lib.execute("UPDATE documents SET doi = ? WHERE doc_id = ?", (stored, BROKEN_DOC))
    lib.commit()
    assert [(x.old, x.doi) for x in learn_dois(lib).reread] == [(stored, "10.1016/j.x.2025.2")]
    assert learn_dois(lib).reread == []
