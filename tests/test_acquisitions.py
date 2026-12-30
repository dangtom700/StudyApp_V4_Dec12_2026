"""Acquisition list: missing papers ranked by citers from core topics, titled by Crossref
(corpus/crossref.py, use/acquisitions.py, `studyapp crossref` / `acquisitions` / `reports`)."""
import csv
import io
import json
import sqlite3
import urllib.error
import urllib.parse

import pytest

from studyapp import cli
from studyapp.corpus import crossref
from studyapp.corpus.doi_match import doi_records, doi_rows, learn_dois, set_owner_doi
from studyapp.use.acquisitions import acquisitions, ghost_missing, serial_missing, unregistered_missing
from studyapp.use.export_reports import export_reports

ITEMS = {
    "10.1038/nature14539": {"DOI": "10.1038/nature14539", "title": ["Deep learning"], "container-title": ["Nature"],
                            "issued": {"date-parts": [[2015, 5, 27]]}, "type": "journal-article",
                            "author": [{"given": "Yann", "family": "LeCun"}, {"given": "Yoshua", "family": "Bengio"},
                                       {"name": "The Deep Learning Consortium"}],
                            "is-referenced-by-count": 80404},
    "10.1007/978-3-662-fc": {"DOI": "10.1007/978-3-662-FC", "title": ["Fuel Cell Fundamentals"], "type": "book",
                             "issued": {"date-parts": [[2016]]}, "author": [{"given": "Ryan", "family": "O'Hayre"}]},
}


class FakeCrossref:
    """Serves ITEMS for the DOIs in a filter=doi:a,doi:b request; others are absent, as on Crossref."""

    def __init__(self, fail: int | None = None, reject: str | None = None):
        self.calls, self.asked, self.fail, self.reject = 0, [], fail, reject     # reject: a DOI answered with 400

    def __call__(self, req, timeout=None):
        self.calls += 1
        assert "StudyAppV4" in req.get_header("User-agent") and "@" not in req.get_header("User-agent")
        if self.fail:
            raise urllib.error.HTTPError(req.full_url, self.fail, "nope", {}, None)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
        dois = [f.removeprefix("doi:") for f in query["filter"][0].split(",")]
        self.asked.append(dois)
        if self.reject in dois:
            raise urllib.error.HTTPError(req.full_url, 400, "bad filter", {}, None)
        items = [ITEMS[d.lower()] for d in dois if d.lower() in ITEMS]
        resp = io.BytesIO(json.dumps({"status": "ok", "message": {"items": items}}).encode())
        resp.__enter__ = lambda *a: resp
        return resp


def _client(opener):
    return crossref.client(min_interval=0.0, opener=opener)


# --- Crossref cache ------------------------------------------------------------

def test_lookup_batches_parses_and_caches(v4):
    opener = FakeCrossref()
    dois = ["10.1038/nature14539", "10.1007/978-3-662-fc"] + [f"10.1/x{i}" for i in range(23)]
    r = crossref.lookup(v4, dois, _client(opener))
    assert opener.calls == 2 and [len(b) for b in opener.asked] == [20, 5]
    assert (r.found, r.not_found, r.failed) == (2, 23, 0)
    w = crossref.works(v4, ["10.1038/nature14539", "10.1007/978-3-662-fc", "10.1/x3", "10.1/never-asked"])
    deep = w["10.1038/nature14539"]
    assert (deep.title, deep.container, deep.year, deep.type, deep.cited_by) == (
        "Deep learning", "Nature", 2015, "journal-article", 80404)
    assert deep.authors == ["LeCun, Yann", "Bengio, Yoshua", "The Deep Learning Consortium"]
    assert w["10.1007/978-3-662-fc"].found and w["10.1007/978-3-662-fc"].container is None   # matched case-insensitively
    assert not w["10.1/x3"].found                                       # asked, not on Crossref: cached as such
    assert "10.1/never-asked" not in w

    again = crossref.lookup(v4, dois, _client(opener))
    assert opener.calls == 2 and again.asked == 0                       # all from the cache
    crossref.lookup(v4, dois[:1], _client(opener), force=True)
    assert opener.calls == 3


def test_a_failed_request_is_not_cached(v4, monkeypatch):
    monkeypatch.setattr(crossref.wikipedia.time, "sleep", lambda s: None)
    r = crossref.lookup(v4, ["10.1038/nature14539"], _client(FakeCrossref(fail=503)))
    assert r.failed == 1 and crossref.works(v4, ["10.1038/nature14539"]) == {}
    r = crossref.lookup(v4, ["10.1038/nature14539"], _client(FakeCrossref()))     # tried again next time
    assert r.found == 1


def test_a_doi_crossref_rejects_doesnt_hold_back_its_batch(v4):
    """One DOI answered 400 failed the 20 in its request, every run (review, 2026-12-13)."""
    opener = FakeCrossref(reject="10.1/bad")
    r = crossref.lookup(v4, ["10.1038/nature14539", "10.1/bad", "10.1/x1"], _client(opener))
    assert opener.asked[1:] == [["10.1038/nature14539"], ["10.1/bad"], ["10.1/x1"]]    # then one at a time
    assert (r.found, r.not_found, r.failed) == (1, 2, 0)
    assert not crossref.works(v4, ["10.1/bad"])["10.1/bad"].found                   # cached: not asked again
    assert crossref.lookup(v4, ["10.1/bad"], _client(FakeCrossref())).asked == 0


def test_an_outage_is_not_split_into_single_requests(v4, monkeypatch):
    monkeypatch.setattr(crossref.wikipedia.time, "sleep", lambda s: None)
    opener = FakeCrossref(fail=503)
    r = crossref.lookup(v4, ["10.1038/nature14539", "10.1/x1"], _client(opener))
    assert r.failed == 2 and opener.calls == crossref.wikipedia.MAX_ATTEMPTS        # one request, retried


def test_a_doi_with_a_comma_is_not_put_in_a_filter(v4):
    opener = FakeCrossref()
    r = crossref.lookup(v4, ["10.1/a,b", "10.1038/nature14539"], _client(opener))
    assert opener.asked == [["10.1038/nature14539"]] and r.skipped == 1


def test_crossref_markup_and_entities_are_cleaned():
    """Crossref titles carry JATS tags and HTML entities, once even escaped twice (seen 2026-12-21)."""
    w = crossref.parse_item({"DOI": "10.1/X", "type": "journal-article",
                             "title": ["Exfoliation of Ti\n        <sub>3</sub>\n        AlC\n        <sub>2</sub>"],
                             "container-title": ["53rd Structures Conference&amp;lt;BR&amp;gt;20th Adaptive Structures"]})
    assert w.title == "Exfoliation of Ti3AlC2"
    assert w.container == "53rd Structures Conference; 20th Adaptive Structures"
    assert crossref.clean("Membranes for CO<sub>2</sub> capture") == "Membranes for CO2 capture"   # a real space stays


def test_cached_records_are_cleaned_when_read(v4):
    """Records cached before the cleaning are cleaned on reading: nothing is asked again."""
    v4.execute("INSERT INTO crossref_works(doi, found, title, container, type, authors, fetched_at) VALUES "
               "('10.1/x', 1, '<scp>High‐Energy</scp>\n   <scp>PEM</scp> cells: R&amp;D', 'Materials &amp; Design', "
               "'journal-article', '[]', 'now')")
    w = crossref.works(v4, ["10.1/x"])["10.1/x"]
    assert (w.title, w.container) == ("High‐Energy PEM cells: R&D", "Materials & Design")


# --- the DOI registry: DOIs cut short in a reference list exist nowhere ----------------

class FakeRegistry:
    """doi.org's handle API: {"responseCode": 1} for a registered DOI, 404 for one that doesn't exist."""

    def __init__(self, registered=(), fail: int | None = None, no_url=()):
        self.registered, self.fail, self.asked = {d.lower() for d in registered}, fail, []
        self.no_url = set(no_url)          # registered, but no URL value: {"responseCode": 200, "values": []}

    def __call__(self, req, timeout=None):
        assert "@" not in req.get_header("User-agent")
        url = urllib.parse.urlparse(req.full_url)
        assert url.netloc == "doi.org" and url.path.startswith("/api/handles/")
        doi = urllib.parse.unquote(url.path.removeprefix("/api/handles/"))
        self.asked.append(doi)
        if self.fail:
            raise urllib.error.HTTPError(req.full_url, self.fail, "nope", {}, None)
        if doi.lower() not in self.registered | self.no_url:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        code = 200 if doi.lower() in self.no_url else 1
        resp = io.BytesIO(json.dumps({"responseCode": code, "handle": doi}).encode())
        resp.__enter__ = lambda *a: resp
        return resp


def _registry(opener):
    return crossref.registry_client(min_interval=0.0, opener=opener)


def test_registry_answers_are_cached_and_a_failure_is_not(v4, monkeypatch):
    monkeypatch.setattr(crossref.wikipedia.time, "sleep", lambda s: None)
    cut, real = "10.1007/978-3", "10.2777/308407"          # cut by a line break; an EU report (DataCite)
    crossref.lookup(v4, [cut, real, DEEP], _client(FakeCrossref()))
    assert crossref.registry_due(v4, [cut, real, DEEP, "10.1/never-asked"]) == [cut, real]   # only Crossref's unknowns
    r = crossref.check_registry(v4, [cut, real], _registry(FakeRegistry(fail=503)))
    assert r.failed == 2 and crossref.registry_due(v4, [cut, real]) == [cut, real]       # tried again next run
    opener = FakeRegistry(registered=[real])
    r = crossref.check_registry(v4, [cut, real], _registry(opener))
    assert (r.asked, r.found, r.not_found, r.failed) == (2, 1, 1, 0) and opener.asked == [cut, real]
    assert crossref.unregistered_dois(v4) == {cut}
    assert crossref.registry_due(v4, [cut, real]) == []
    odd = "10.6633/ijns.201709.19(5).01"                   # a real one with no URL value on doi.org
    crossref.lookup(v4, [odd], _client(FakeCrossref()))
    opener = FakeRegistry(no_url=[odd])
    assert crossref.check_registry(v4, [odd], _registry(opener)).found == 1
    assert opener.asked == [odd] and odd not in crossref.unregistered_dois(v4)      # parentheses quoted and back


def test_a_doi_that_exists_nowhere_leaves_the_list(library):
    crossref.lookup(library, [DEEP, FCBOOK, EDGEPAPER], _client(FakeCrossref()))      # EDGEPAPER: not on Crossref
    assert EDGEPAPER in {a.doi for a in acquisitions(library, min_citers=3)}           # not asked yet: kept
    crossref.check_registry(library, [EDGEPAPER], _registry(FakeRegistry(registered=[EDGEPAPER])))
    assert EDGEPAPER in {a.doi for a in acquisitions(library, min_citers=3)}           # registered elsewhere: kept
    crossref.check_registry(library, [EDGEPAPER], _registry(FakeRegistry()))
    assert {a.doi for a in acquisitions(library, min_citers=3)} == {DEEP, FCBOOK}
    assert [m.doi for m in unregistered_missing(library, 3)] == [EDGEPAPER]


def test_cli_crossref_asks_the_registry_only_about_crossrefs_unknowns(library, source_paths, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    registry, real_client, real_registry = FakeRegistry(), crossref.client, crossref.registry_client
    monkeypatch.setattr(crossref, "client", lambda **kw: real_client(min_interval=0.0, opener=FakeCrossref()))
    monkeypatch.setattr(crossref, "registry_client", lambda **kw: real_registry(min_interval=0.0, opener=registry))
    assert cli.main(["crossref", "--min", "3"]) == 0
    assert registry.asked == [EDGEPAPER]
    out = capsys.readouterr().out
    assert "1 DOI unknown to Crossref exists nowhere" in out
    assert cli.main(["crossref", "--min", "3"]) == 0 and registry.asked == [EDGEPAPER]     # cached
    assert cli.main(["acquisitions", "--min", "3"]) == 0
    assert "(1 DOI that exists nowhere left off the list" in capsys.readouterr().out


def test_a_journals_own_doi_leaves_the_list(library, tmp_path):
    """Cochrane reviews cut back to the journal's DOI 10.1002/14651858 pooled 25 different
    reviews; doi.org knows the journal, so the registry check kept it (2026-12-21)."""
    library.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) VALUES "
                    "(?, 1, 'Cochrane Database of Systematic Reviews', 'journal', '[]', 'now')", (EDGEPAPER,))
    library.commit()
    assert {a.doi for a in acquisitions(library, min_citers=3)} == {DEEP, FCBOOK}
    assert [m.doi for m in serial_missing(library, 3)] == [EDGEPAPER]
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "1 DOI of a whole journal or series" in text and "Cochrane" not in text


def test_a_known_ghost_doi_leaves_the_list(library, tmp_path, monkeypatch):
    """A reference manager stamped the IPCC 2013 summary's DOI onto unrelated references:
    34 citers, none naming it (2026-12-23)."""
    assert "10.1017/cbo9781107415324.004" in crossref.GHOST_DOIS
    monkeypatch.setattr(crossref, "GHOST_DOIS", frozenset({EDGEPAPER}))
    assert {a.doi for a in acquisitions(library, min_citers=3)} == {DEEP, FCBOOK}
    assert [m.doi for m in ghost_missing(library, 3)] == [EDGEPAPER]
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "1 DOI that reference managers attach to unrelated references" in text and "10.1/edge" not in text


def test_cli_acquisitions_counts_journal_dois_left_off(library, source_paths, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    library.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) VALUES "
                    "(?, 1, 'Cochrane Database of Systematic Reviews', 'journal', '[]', 'now')", (EDGEPAPER,))
    library.commit()
    assert cli.main(["acquisitions", "--min", "3"]) == 0
    out = capsys.readouterr().out
    assert "(1 DOI of a whole journal or series left off the list" in out and EDGEPAPER not in out


def test_cli_acquisitions_counts_ghost_dois_left_off(library, source_paths, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    monkeypatch.setattr(crossref, "GHOST_DOIS", frozenset({EDGEPAPER}))
    assert cli.main(["acquisitions", "--min", "3"]) == 0
    out = capsys.readouterr().out
    assert "(1 DOI that reference managers attach to unrelated references left off the list)" in out
    assert EDGEPAPER not in out


def test_report_header_counts_crossref_records_on_the_list_only(library, tmp_path):
    """The header said '91 papers · 97 with a Crossref record': it counted the held ones too."""
    crossref.lookup(library, [DEEP, FCBOOK], _client(FakeCrossref()))     # FCBOOK is held: listed apart
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "**2 papers** · 1 with a Crossref record" in text


def test_report_note_counts_what_was_left_off(library, tmp_path):
    crossref.lookup(library, [DEEP, FCBOOK, EDGEPAPER], _client(FakeCrossref()))
    crossref.check_registry(library, [EDGEPAPER], _registry(FakeRegistry()))
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "Left off: 1 DOI that exists nowhere" in text and "10.1/edge" not in text


# --- ranking ---------------------------------------------------------------------

CORE, EDGE = 1, 2                    # a concept many documents cover; one few do
DEEP, FCBOOK, EDGEPAPER, OWNED, RARE = "10.1038/nature14539", "10.1007/978-3-662-fc", "10.1/edge", "10.1/owned", "10.1/rare"


def _doc(conn, doc_id, kind, title, doi=None, pages=None):
    conn.execute("INSERT INTO documents(doc_id, kind, title, doi, page_count, text_status, text_source, ingested_at) "
                 "VALUES (?, ?, ?, ?, ?, 'ok', 'pdf', 'now')", (doc_id, kind, title, doi, pages))


@pytest.fixture
def library(v4):
    core_docs = [f"c{i}" * 32 for i in range(5)]
    edge_docs = [f"e{i}" * 32 for i in range(3)]
    for d in core_docs:
        _doc(v4, d, "article", f"core paper {d[:2]}")
    for d in edge_docs:
        _doc(v4, d, "article", f"edge paper {d[:2]}")
    _doc(v4, "b0" * 32, "book", "O'Hayre, Ryan_Cha, Suk-Won - Fuel Cell Fundamentals (2016, Wiley) - libgen.li")  # no DOI
    _doc(v4, "d0" * 32, "article", "Owned paper", doi="10.1/OWNED")
    v4.executemany("INSERT INTO concepts VALUES (?, ?, 'article', ?, 'active')",
                   [(CORE, "pem fuel cell", 30), (EDGE, "flotation", 3)])
    v4.executemany("INSERT INTO concept_labels VALUES (?, ?, 'pref', 1)", [(CORE, "pem fuel cell"), (EDGE, "flotation")])
    v4.executemany("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 0.5, 5, 'inferred')",
                   [(d, CORE) for d in core_docs] + [(d, EDGE) for d in edge_docs] + [("b0" * 32, CORE)])
    cites = ([(d, DEEP) for d in core_docs[:3]]                         # 3 core citers
             + [(d, EDGEPAPER) for d in edge_docs]                      # 3 edge citers
             + [(d, FCBOOK) for d in core_docs[:3]]
             + [(d, OWNED) for d in core_docs] + [(core_docs[0], RARE)])
    v4.executemany("INSERT INTO citations VALUES (?, ?, ?)",
                   [(s, doi, f"[1] A. Author, Some reference for {doi}, 2019.") for s, doi in cites])
    v4.commit()
    return v4


def test_core_citers_outrank_the_same_number_from_the_edge(library):
    ranked = acquisitions(library, min_citers=3)
    dois = [a.doi for a in ranked]
    assert set(dois) == {DEEP, FCBOOK, EDGEPAPER}                        # owned and rarely cited ones left out
    assert dois.index(DEEP) < dois.index(EDGEPAPER)
    by = {a.doi: a for a in ranked}
    assert by[DEEP].citers == by[EDGEPAPER].citers == 3
    assert by[DEEP].concepts == ["pem fuel cell"] and by[EDGEPAPER].concepts == ["flotation"]


def test_thin_marker_comes_from_the_coverage_flags(library):
    by = {a.doi: a for a in acquisitions(library, min_citers=3)}
    assert by[EDGEPAPER].thin == ["flotation"]                           # no substantive book covers it
    assert by[DEEP].thin == []                                           # the fuel cell book does


def test_crossref_metadata_when_cached_else_the_reference_text(library):
    crossref.lookup(library, [DEEP, FCBOOK, EDGEPAPER], _client(FakeCrossref()))
    by = {a.doi: a for a in acquisitions(library, min_citers=3)}
    assert (by[DEEP].title, by[DEEP].container, by[DEEP].year) == ("Deep learning", "Nature", 2015)
    assert by[EDGEPAPER].title is None and "Some reference for 10.1/edge" in by[EDGEPAPER].label


def test_maybe_in_library_matches_title_and_kind(library):
    crossref.lookup(library, [DEEP, FCBOOK], _client(FakeCrossref()))
    library.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
                    "VALUES (?, 'book', 'Deep Learning', 'ok', 'pdf', 'now')", ("dd" * 32,))
    by = {a.doi: a for a in acquisitions(library, min_citers=3)}
    assert by[FCBOOK].held == "b0" * 32                                  # the same book, held without a DOI
    assert by[DEEP].held is None                                         # an article is not the book of that name


AMT = "10.1007/978-1-4939-2113-3"


def test_lookup_stores_subtitles_and_asks_once_for_those_cached_without(v4):
    """Crossref keeps a book's subtitle apart ('Additive Manufacturing Technologies' +
    '3D Printing, Rapid Prototyping, and Direct Digital Manufacturing'); records cached
    before it was asked for are asked again, once (2026-12-22)."""
    ITEMS[AMT] = {"DOI": AMT, "title": ["Additive Manufacturing Technologies"], "type": "book",
                  "subtitle": ["3D Printing, Rapid Prototyping, and Direct Digital Manufacturing"]}
    try:
        v4.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) VALUES "
                   "(?, 1, 'Additive Manufacturing Technologies', 'book', '[]', 'then')", (AMT,))
        v4.commit()
        assert crossref.works(v4, [AMT])[AMT].subtitle is None             # never asked for
        opener = FakeCrossref()
        crossref.lookup(v4, [AMT, DEEP], _client(opener))
        assert opener.asked == [[AMT, DEEP]]
        w = crossref.works(v4, [AMT, DEEP])
        assert w[AMT].subtitle == "3D Printing, Rapid Prototyping, and Direct Digital Manufacturing"
        assert w[DEEP].subtitle == ""                                       # asked: it has none
        assert crossref.lookup(v4, [AMT, DEEP], _client(opener)).asked == 0
    finally:
        del ITEMS[AMT]


def test_a_book_is_held_under_its_title_and_subtitle(library):
    library.execute("INSERT INTO crossref_works(doi, found, title, subtitle, type, authors, fetched_at) VALUES "
                    "(?, 1, 'Additive Manufacturing Technologies', "
                    "'3D Printing, Rapid Prototyping, and Direct Digital Manufacturing', 'book', '[]', 'now')", (DEEP,))
    _doc(library, "dd" * 32, "book", "Additive Manufacturing Technologies 3D Printing Rapid Prototyping and Direct "
                                     "Digital Manufacturing 2nd Edition")
    library.commit()
    a = {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP]
    assert a.held == "dd" * 32
    assert a.title == ("Additive Manufacturing Technologies: 3D Printing, Rapid Prototyping, and Direct "
                       "Digital Manufacturing")                             # shown whole


def test_maybe_in_library_drops_a_subtitle_on_one_side_only(library):
    """Two different books sharing a main title must not match on it (seen on the real
    library: 'Advancing cybersecurity: a comprehensive review ...' vs 'Advancing
    cybersecurity: AI-driven computer vision ...')."""
    ITEMS["10.1007/978-3-662-fc"]["title"] = ["Fuel Cell Fundamentals: Catalysis"]
    try:
        crossref.lookup(library, [FCBOOK], _client(FakeCrossref()))
        library.execute("UPDATE documents SET title = 'Fuel Cell Fundamentals: Membranes' WHERE doc_id = ?", ("b0" * 32,))
        assert {a.doi: a for a in acquisitions(library, min_citers=3)}[FCBOOK].held is None
        library.execute("UPDATE documents SET title = 'Fuel Cell Fundamentals' WHERE doc_id = ?", ("b0" * 32,))
        assert {a.doi: a for a in acquisitions(library, min_citers=3)}[FCBOOK].held == "b0" * 32   # held without it
    finally:
        ITEMS["10.1007/978-3-662-fc"]["title"] = ["Fuel Cell Fundamentals"]


def test_a_dash_starts_a_subtitle_too(library):
    """'Climate Change 2021 – The Physical Science Basis' was held as 'Climate Change 2021' and listed (2026-12-30)."""
    ITEMS["10.1007/978-3-662-fc"]["title"] = ["Fuel Cell Fundamentals \u2013 Catalysis: A Report"]
    try:
        crossref.lookup(library, [FCBOOK], _client(FakeCrossref()))
        assert {a.doi: a for a in acquisitions(library, min_citers=3)}[FCBOOK].held == "b0" * 32
        library.execute("UPDATE documents SET title = 'Fuel Cell Fundamentals \u2013 Membranes' WHERE doc_id = ?", ("b0" * 32,))
        assert {a.doi: a for a in acquisitions(library, min_citers=3)}[FCBOOK].held is None
    finally:
        ITEMS["10.1007/978-3-662-fc"]["title"] = ["Fuel Cell Fundamentals"]


def test_an_article_needs_its_whole_title(library):
    """'Microplastics in the Marine Environment: A Review of the Methods ...' (Hidalgo-Ruz
    2012) is not 'Microplastics in the marine environment' (Andrady 2011): seen 2026-12-19."""
    library.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) VALUES "
                    "(?, 1, 'Deep learning: a review of methods', 'journal-article', '[]', 'now')", (DEEP,))
    _doc(library, "dd" * 32, "article", "Deep Learning")
    library.commit()
    assert {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP].held is None
    library.execute("UPDATE documents SET title = 'Deep learning: A review of methods' WHERE doc_id = ?", ("dd" * 32,))
    library.commit()
    assert {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP].held == "dd" * 32


def test_a_conference_paper_is_held_by_an_article_of_that_title(library, tmp_path):
    library.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) VALUES "
                    "(?, 1, 'Why Should I Trust You?', 'proceedings-article', '[]', 'now')", (DEEP,))
    _doc(library, "dd" * 32, "article", "Why Should I Trust You", doi="10.1145/other-venue")
    library.commit()
    a = {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP]
    assert (a.held, a.held_doi) == ("dd" * 32, "10.1145/other-venue")
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "(as 10.1145/other-venue)" in text and f"--doi {DEEP}" not in text    # never swap its own DOI away


def test_a_chapter_is_held_by_its_book(library):
    """The owner downloaded 'Transdisciplinary Perspectives on Complex Systems' twice for a
    chapter on the list; dedupe deleted it both times: the book was in the library."""
    library.execute("INSERT INTO crossref_works(doi, found, title, container, type, authors, fetched_at) VALUES "
                    "(?, 1, 'Digital Twin: Mitigating Unpredictable Behavior', "
                    "'Transdisciplinary Perspectives on Complex Systems', 'book-chapter', '[]', 'now')", (DEEP,))
    _doc(library, "dd" * 32, "book", "Transdisciplinary perspectives on complex systems - New findings and approaches")
    library.commit()
    a = {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP]
    assert (a.held, a.held_via) == ("dd" * 32, "book")
    assert {a.doi: a for a in acquisitions(library, min_citers=3)}[FCBOOK].held_via is None   # not looked up


def _page(conn, doc_id, text, page_no=1):
    conn.execute("INSERT INTO pages(doc_id, page_no, text) VALUES (?, ?, ?)", (doc_id, page_no, text))


def test_a_chapter_must_be_in_the_books_contents(library, tmp_path):
    """Three library books are called 'Artificial Intelligence in Healthcare'; none is the one
    cited, though a later page of one names the chapter (2026-12-28)."""
    library.execute("INSERT INTO crossref_works(doi, found, title, container, type, authors, fetched_at) VALUES "
                    "(?, 1, 'The rise of AI in healthcare applications', 'AI in Healthcare', 'book-chapter', '[]', "
                    "'now')", (DEEP,))
    _doc(library, "dc" * 32, "book", "AI in Healthcare")
    _page(library, "dc" * 32, "Contents 1 Something else")
    _page(library, "dc" * 32, "[7] Bohr A. The rise of AI in healthcare applications, 2020", 300)
    held = lambda: {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP]      # noqa: E731
    assert held().held is None and held().held_via is None
    _doc(library, "dd" * 32, "book", "AI in Healthcare")                  # the right one, second of that title
    _page(library, "dd" * 32, "Contents 2 The rise of AI in health-\ncare applications . . . 25", 7)
    assert (held().held, held().held_via, held().held_sure) == ("dd" * 32, "book", True)
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "## Maybe" not in text and "The rise of AI" in text.split("## Held under another DOI or in a book")[1]


def test_an_article_with_its_own_doi_must_have_the_author(library):
    """Li's 'The internet of things: a survey' (2014) is not Atzori's (2010)."""
    library.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) VALUES "
                    "(?, 1, 'The internet of things: a survey', 'journal-article', '[\"Li, Shancang\"]', 'now')", (DEEP,))
    _doc(library, "dd" * 32, "article", "The Internet of Things A survey", doi="10.1016/j.comnet.2010.05.010")
    _page(library, "dd" * 32, "The Internet of Things: A survey Luigi Atzori, Italy")
    held = lambda: {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP]      # noqa: E731
    assert held().held is None
    library.execute("UPDATE pages SET text = 'The Internet of Things: A survey Shancang Li1∗'")
    assert (held().held, held().held_sure) == ("dd" * 32, True)
    library.execute("UPDATE pages SET text = 'garbled'")
    library.execute("UPDATE documents SET doi = NULL WHERE doc_id = ?", ("dd" * 32,))
    assert (held().held, held().held_sure) == ("dd" * 32, False)           # a scan: the owner decides


def _unet(library, pages):
    library.execute("INSERT INTO crossref_works(doi, found, title, container, type, authors, fetched_at) VALUES "
                    "(?, 1, 'U-Net: Convolutional Networks for Biomedical Image Segmentation', "
                    "'Lecture Notes in Computer Science', 'book-chapter', '[]', 'now')", (DEEP,))
    _doc(library, "dd" * 32, "book", "U-Net Convolutional Networks for Biomedical Image Segmentation", pages=pages)
    library.commit()
    return {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP]


def test_a_chapter_is_held_by_a_document_of_its_whole_title(library):
    """A chapter downloaded alone: Crossref names the series ('Lecture Notes in Computer
    Science') as its container, so only the chapter's title finds it."""
    a = _unet(library, pages=8)
    assert (a.held, a.held_via) == ("dd" * 32, "title")


def test_a_long_document_of_a_chapter_title_is_its_volume(library):
    """U-Net (2026-12-23): the library's 'U-Net ...' is the whole 801-page MICCAI 2015 volume,
    filed under the chapter it was got for. It holds the chapter like the chapter's book, and
    the chapter's DOI must not be offered for it."""
    a = _unet(library, pages=801)
    assert (a.held, a.held_via) == ("dd" * 32, "book")


def test_report_offers_no_doi_for_a_chapter_s_volume(library, tmp_path):
    _unet(library, pages=801)
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "its book: " in text and f"--doi {DEEP}" not in text


def test_a_short_chapter_title_is_not_a_book(library):
    """A handbook chapter 'Deep learning' is not the book of that name."""
    library.execute("INSERT INTO crossref_works(doi, found, title, container, type, authors, fetched_at) VALUES "
                    "(?, 1, 'Deep Learning', 'Handbook of Things', 'book-chapter', '[]', 'now')", (DEEP,))
    _doc(library, "dd" * 32, "book", "Deep Learning")
    library.commit()
    assert {a.doi: a for a in acquisitions(library, min_citers=3)}[DEEP].held is None


def test_a_footnote_mark_on_a_crossref_title_is_ignored(library):
    """'User Acceptance of Information Technology: Toward A Unified View1' (Crossref) is the
    library's '... Toward A Unified View'; a formula such as CO2 keeps its digit."""
    library.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) VALUES "
                    "(?, 1, 'User Acceptance of Information Technology: Toward A Unified View1', 'journal-article', "
                    "'[]', 'now'), (?, 1, 'Membranes for the capture of CO2', 'journal-article', '[]', 'now')",
                    (DEEP, EDGEPAPER))
    _doc(library, "dd" * 32, "article", "User Acceptance of Information Technology Toward A Unified View")
    _doc(library, "ee" * 32, "article", "Membranes for the capture of CO")
    library.commit()
    by = {a.doi: a for a in acquisitions(library, min_citers=3)}
    assert by[DEEP].held == "dd" * 32 and by[EDGEPAPER].held is None


def test_report_lists_papers_maybe_held_apart(library, tmp_path):
    crossref.lookup(library, [DEEP, FCBOOK], _client(FakeCrossref()))
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    ranked, apart = text.split("## Maybe in the library already")
    assert "Fuel Cell Fundamentals" not in ranked and "1. **[Deep learning]" in ranked
    assert "Fuel Cell Fundamentals" in apart and "--doi 10.1007/978-3-662-fc" in apart


# --- commands and the vault ----------------------------------------------------------

def test_cli_acquisitions_prints_and_writes_csv(library, source_paths, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    assert cli.main(["acquisitions", "--min", "3", "--top", "2"]) == 0
    out = capsys.readouterr().out
    assert DEEP in out and FCBOOK in out and EDGEPAPER not in out       # the two core papers first
    target = tmp_path / "acq.csv"
    assert cli.main(["acquisitions", "--min", "3", "--csv", str(target)]) == 0
    with open(target, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert [r["doi"] for r in rows] == [FCBOOK, DEEP, EDGEPAPER]       # a tie goes by DOI
    assert rows[0]["concepts"] == "pem fuel cell" and rows[2]["thin"] == "flotation"


def test_cli_crossref_offline_asks_nothing(library, source_paths, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    monkeypatch.setattr(crossref, "client", lambda **kw: pytest.fail("no client when offline"))
    assert cli.main(["crossref", "--min", "3", "--offline"]) == 0
    assert "offline" in capsys.readouterr().out
    assert "crossref" in cli.LOCKED_COMMANDS and "acquisitions" not in cli.LOCKED_COMMANDS


def test_report_note_lists_acquisitions_with_links_to_doi(library, tmp_path):
    crossref.lookup(library, [DEEP], _client(FakeCrossref()))
    export_reports(library, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "https://doi.org/10.1038/nature14539" in text and "Deep learning" in text
    assert " · LeCun, Bengio et al. · " in text                         # family names: no "LeCun, Yann, Bengio"
    assert "[Pem fuel cell](../concepts/" in text
    assert "acquisitions.md" in (tmp_path / "notes" / "reports" / "INDEX.md").read_text(encoding="utf-8")


# --- DOIs learned and set (corpus/doi_match.py) -------------------------------------

LEARNER = "l" * 64          # the owner downloaded EDGEPAPER: its PDF shows no DOI


@pytest.fixture
def downloaded(library):
    library.execute("INSERT INTO crossref_works(doi, found, title, type, authors, fetched_at) "
                    "VALUES (?, 1, 'Froth flotation of fine particles', 'journal-article', '[\"Smith, Jane\"]', 'now')",
                    (EDGEPAPER,))
    _doc(library, LEARNER, "article", "Froth flotation downloaded")
    library.execute("INSERT INTO pages(doc_id, page_no, text) VALUES (?, 1, ?)",
                    (LEARNER, "Minerals Engineering 1999\nFroth flotation of\nfine particles\nJ. Smith"))
    library.commit()
    return library


def test_a_learned_doi_leaves_the_list_and_is_listed_as_learned(downloaded, tmp_path):
    assert EDGEPAPER in {a.doi for a in acquisitions(downloaded, min_citers=3)}
    learn_dois(downloaded)
    assert EDGEPAPER not in {a.doi for a in acquisitions(downloaded, min_citers=3)}
    export_reports(downloaded, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "1 DOI learned from Crossref titles" in text                 # header line
    assert "## DOIs learned" in text and "https://doi.org/10.1/edge" in text
    assert "Froth flotation downloaded" in text and "Froth flotation of fine particles" in text
    assert "--doi none" in text                                         # how to undo
    assert "DOIs you set" not in text


def test_owner_dois_are_listed_apart(downloaded, tmp_path):
    set_owner_doi(downloaded, "d0" * 32, "10.1234/mine")
    export_reports(downloaded, tmp_path / "notes", min_citers=3)
    text = (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")
    assert "### DOIs you set" in text and "https://doi.org/10.1234/mine" in text


def test_no_section_without_records(library, tmp_path):
    export_reports(library, tmp_path / "notes", min_citers=3)
    assert "DOIs learned" not in (tmp_path / "notes" / "reports" / "acquisitions.md").read_text(encoding="utf-8")


def test_cli_acquisitions_counts_learned_dois(downloaded, source_paths, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    learn_dois(downloaded)
    assert cli.main(["acquisitions", "--min", "3"]) == 0
    assert "1 DOI learned from Crossref titles" in capsys.readouterr().out


def test_doi_records_on_a_v17_db_is_empty(tmp_path):
    conn = sqlite3.connect(tmp_path / "old.db")                         # no doc_doi table
    assert doi_records(conn) == [] and doi_rows(conn) == {}


# --- papers Crossref has no record of (arXiv, EU reports): matched by their references --------

ARXIV = "10.48550/arxiv.1512.03385"


def _cite(conn, texts):
    for i, t in enumerate(texts):
        conn.execute("INSERT INTO citations VALUES (?, ?, ?)", (f"c{i}" * 32, ARXIV, t))
    conn.commit()


def test_a_paper_without_a_record_is_held_by_the_title_its_references_give(library):
    _doc(library, "a9" * 32, "article", "Deep Residual Learning for Image Recognition", doi="10.1109/CVPR.2016.90")
    _cite(library, ['K. He, X. Zhang, "Deep residual learning for image recognition," arXiv, 2015',
                    "He K, Zhang X. Deep Residual Learning for Image\nRecognition. 2016", "[4] He et al., 2015."])
    a = {x.doi: x for x in acquisitions(library, 3)}[ARXIV]
    assert (a.held, a.held_via, a.held_doi) == ("a9" * 32, "title", "10.1109/CVPR.2016.90")


@pytest.mark.parametrize("title, texts", [
    ("Deep Residual Learning for Image Recognition",            # one reference only: may be run-on text
     ["He K. Deep residual learning for image recognition. 2015", "He 2015", "He 2015"]),
    ("Residual Learning for Image Recognition", ["He K. Deep residual learning for image recognition. 2015"] * 3),
    ("Industry 5.0 for Europe", ["Breque M. Industry 5.0 for Europe: towards resilience. 2021"] * 3),   # a longer title
    ("Deep learning", ["LeCun Y. Deep learning. 2015"] * 3),    # too short to tell
])
def test_a_reference_must_give_the_whole_title(library, title, texts):
    _doc(library, "a9" * 32, "article", title)
    _cite(library, texts)
    assert {x.doi: x for x in acquisitions(library, 3)}[ARXIV].held is None
