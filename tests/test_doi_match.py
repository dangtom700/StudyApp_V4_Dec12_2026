"""DOIs not found on page 1: learned from a Crossref title match, or set by the owner
(corpus/doi_match.py, `studyapp crossref`, `studyapp meta --doi`)."""
import sqlite3

import pytest
from test_pdf import DOI, _ingest, _make_pdf, _put, _words

from studyapp.corpus.doi_match import effective_doi


def doi_of(conn, sha):
    return conn.execute("SELECT doi FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0]


def kind_of(conn, sha):
    return conn.execute("SELECT kind FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0]


# --- the table, the precedence, ingest --------------------------------------------

def test_schema_v18_has_doc_doi(v4):
    assert v4.execute("PRAGMA user_version").fetchone()[0] == 18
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
