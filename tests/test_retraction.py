"""Retracted papers kept out of the library (prep/retraction.py, `add` step 1, `studyapp retracted`)."""
import io
import json
import urllib.parse
from datetime import datetime, timezone

import pytest
from test_acquisitions import DEEP, EDGEPAPER, FCBOOK
from test_acquisitions import library as acq_library  # noqa: F401 -- a fixture, used by name below
from test_pdf import _make_pdf, _put, _words

from studyapp import cli
from studyapp.corpus import crossref
from studyapp.ingest.pdf import ingest_pdfs
from studyapp.prep import retraction as rt
from studyapp.prep.common import record_name
from studyapp.use.acquisitions import acquisitions, retracted_missing

DOI_OK = "10.1016/j.energy.2024.100001"
DOI_RETRACTED = "10.1016/j.ijhydene.2022.07.251"
TITLE_RETRACTED = "Model parameters identification of the PEMFCs using an improved design of Crow Search Algorithm"


def _item(doi, title, updates=(), update_to=()):
    item = {"DOI": doi, "title": [title]}
    if updates:
        item["updated-by"] = [{"DOI": d, "type": t, "source": s} for d, t, s in updates]
    if update_to:
        item["update-to"] = [{"DOI": d, "type": t, "source": "publisher"} for d, t in update_to]
    return item


ITEMS = {
    DOI_RETRACTED.lower(): _item(DOI_RETRACTED, "RETRACTED: " + TITLE_RETRACTED,
                                 [(DOI_RETRACTED, "retraction", "publisher"), ("10.1016/x.erratum", "erratum", "publisher")]),
    DOI_OK: _item(DOI_OK, "A sound paper on hydrogen storage", [("10.1016/x.erratum2", "erratum", "publisher")]),
}


class Fake:
    def __init__(self, items=None):
        self.items, self.calls, self.asked = items or ITEMS, 0, []

    def __call__(self, req, timeout=None):
        self.calls += 1
        query = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
        assert "updated-by" in query["select"][0]
        dois = [f.removeprefix("doi:") for f in query["filter"][0].split(",")]
        self.asked += dois
        items = [self.items[d.lower()] for d in dois if d.lower() in self.items]
        resp = io.BytesIO(json.dumps({"message": {"items": items}}).encode())
        resp.__enter__ = lambda *a: resp
        return resp


def api(opener):
    return crossref.client(min_interval=0.0, opener=opener)


# --- the signals ------------------------------------------------------------------

@pytest.mark.parametrize("name", [      # download names and titles of the 11 in the real library
    "RETRACTED--Enhancing-hydrovoltaic-power-generation-wit_2024_International-Jo.pdf",
    "RETRACTED: Yearly performance of a hybrid PV operating with nanofluid",
    "Retraction-notice-to--Evaluation-of-solar-and-biomass-perspectiv_2025_Renewa.pdf",
    "Retraction notice to \u201cNew upper bound on the solution of the continuous coupled algebraic Riccati equation\u201d",
    "Retraction notice to \"Performance improvement of PEM fuel cell power system\"",
    "RETRACTED ARTICLE: Artificial intelligence-based solutions for climate change: a review",
    "Retraction Note: Deep learning for fault diagnosis",
    "WITHDRAWN: Some paper",
    "Withdrawal notice to: \u2018Real-time carbon footprint assessment based on energy consumption\u2019",
    "Withdrawal-notice-to--Real-time-carbon-footprint-assessm_2024_Renewable-and.pdf",
])
def test_names_and_titles_that_say_retracted(name):
    assert rt.offline_signal(names=(name,)) == "name"
    assert rt.offline_signal(titles=(name,)) == "title"


@pytest.mark.parametrize("name", [
    "Retraction Watch and the integrity of science.pdf",       # about retractions, not one
    "Retracted states of a stealth satellite morphing structure",
    "Withdrawn from service_ asset management.pdf",            # a book title in ordinary case
    "Hydrogen-retraction-kinetics-in-metal-hydrides_2024_Energy.pdf",
])
def test_ordinary_titles_are_not_signals(name):
    assert rt.offline_signal(names=(name,), titles=(name,)) is None


def test_page_stamps():
    notice = "Applied Energy 286 (2021) 116312\nAvailable online 22 January 2021\nRetraction notice\nRetraction notice to ..."
    assert rt.offline_signal(pages=[notice]) == "stamp"
    assert rt.offline_signal(pages=["Energy 219 (2021) 1\nSome title\n", "text\nRETRACTED\nmore text"]) == "stamp"
    assert rt.offline_signal(pages=["Energy Reviews 192 (2024) 114555\nWithdrawal notice to: \u2018Real-time"]) == "stamp"
    assert rt.offline_signal(pages=["RETRACTED: Yearly performance of a hybrid PV"]) == "stamp"
    body = ("A hybrid framework\nthe plunger is at a retracted position\nbetween its extended and retracted states\n"
            "see Retraction Watch\n")
    assert rt.offline_signal(pages=[body, body]) is None
    assert rt.offline_signal(pages=["x " * 400 + "\nRetraction notice"]) is None      # not in the heading


def test_titles_agree():
    theirs = "RETRACTED: " + TITLE_RETRACTED
    assert rt.titles_agree(["Model-parameters-identification-of-the-PEMFCs-using-an-imp_2022_International-Jo.pdf"],
                           theirs)
    assert rt.titles_agree([None, TITLE_RETRACTED], theirs)
    assert not rt.titles_agree(["A sound paper on hydrogen storage"], theirs)
    assert not rt.titles_agree(["x"], theirs) and not rt.titles_agree([TITLE_RETRACTED], None)


# --- Crossref -----------------------------------------------------------------------

def test_crossref_parses_retractions_and_not_errata():
    w = crossref.parse_item(ITEMS[DOI_RETRACTED.lower()])
    assert (w.retraction.type, w.retraction.notice_doi, w.retraction.source) == ("retraction", DOI_RETRACTED.lower(),
                                                                                  "publisher")
    assert crossref.parse_item(ITEMS[DOI_OK]).retraction is None
    notice = crossref.parse_item(_item("10.1/notice", "Retraction notice to X", update_to=[("10.1/x", "retraction")]))
    assert notice.retraction.notice_doi == "10.1/notice"
    withdrawn = crossref.parse_item(_item("10.1/w", "W", [("10.1/w", "withdrawal", "retraction-watch")]))
    assert withdrawn.retraction.type == "withdrawal"
    concern = crossref.parse_item(_item("10.1/c", "C", [("10.1/c2", "expression_of_concern", "publisher")]))
    assert concern.retraction is None


def test_check_retractions_caches_every_answer(v4):
    opener = Fake()
    r = crossref.check_retractions(v4, [DOI_RETRACTED, DOI_OK, "10.1/unknown"], api(opener))
    assert (r.asked, r.requests) == (3, 1)
    checks = crossref.checks(v4)
    assert checks[DOI_RETRACTED.lower()].retracted and checks[DOI_RETRACTED.lower()].title.startswith("RETRACTED")
    assert not checks[DOI_OK].retracted and not checks["10.1/unknown"].retracted
    assert crossref.retracted_dois(v4) == {DOI_RETRACTED.lower()}


def test_due_asks_new_dois_and_rechecks_old_ones(v4):
    crossref.check_retractions(v4, [DOI_OK], api(Fake()))
    assert rt.due(v4, [DOI_OK, "10.1/new"], recheck=True) == ["10.1/new"]
    later = datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1)
    assert rt.due(v4, [DOI_OK, "10.1/new"], recheck=True, today=later) == ["10.1/new", DOI_OK]
    assert rt.due(v4, [DOI_OK, "10.1/new"], recheck=False, today=later) == ["10.1/new"]
    assert rt.due(v4, [DOI_OK], recheck=False, force=True) == [DOI_OK]


# --- the library --------------------------------------------------------------------

@pytest.fixture
def shelf(v4, source_paths):
    """Three ingested articles: a sound one, one named RETRACTED--, and one whose DOI Crossref flags."""
    folder = source_paths.articles_dir
    sound = _put(folder, _make_pdf([f"doi:{DOI_OK} " + _words("alpha", 300)]))
    named = _put(folder, _make_pdf([_words("beta", 300)]))
    flagged = _put(folder, _make_pdf([f"doi:{DOI_RETRACTED} " + _words("gamma", 300)]))
    ingest_pdfs(v4, source_paths, [folder], "articles", jobs=1)
    record_name(v4, named[0], "articles", "RETRACTED--Minimization-of-energy-consumption-by-building-shape-_2021_Energy.pdf")
    record_name(v4, flagged[0], "articles",
                "Model-parameters-identification-of-the-PEMFCs-using-an-imp_2022_International-Jo.pdf")
    v4.commit()
    return {"sound": sound, "named": named, "flagged": flagged}


def _ids(conn):
    return {d for (d,) in conn.execute("SELECT doc_id FROM documents")}


def test_purge_removes_rows_and_pdfs_and_records_them(v4, source_paths, shelf):
    opener = Fake()
    r = rt.purge_library(v4, source_paths, api(opener))
    assert {x.doc_id: x.reason for x in r.removed} == {shelf["named"][0]: "name", shelf["flagged"][0]: "crossref"}
    assert _ids(v4) == {shelf["sound"][0]}
    assert not shelf["named"][1].exists() and not shelf["flagged"][1].exists() and shelf["sound"][1].exists()
    gone = (shelf["named"][0], shelf["flagged"][0])
    for table in ("pages", "chunks", "doc_text", "file_names", "doc_terms", "stage_state"):
        assert v4.execute(f"SELECT count(*) FROM {table} WHERE doc_id IN (?, ?)", gone).fetchone()[0] == 0
    kept = {(d, n, reason, action) for d, n, reason, action in
            v4.execute("SELECT doc_id, name, reason, action FROM retractions")}
    assert (shelf["named"][0], "RETRACTED--Minimization-of-energy-consumption-by-building-shape-_2021_Energy.pdf",
            "name", "removed") in kept
    # Again: nothing asked (all cached), nothing removed, no page read twice.
    again = rt.purge_library(v4, source_paths, api(opener))
    assert opener.calls == 1 and again.removed == [] and again.scanned == 0


def test_purge_leaves_a_document_whose_title_disagrees_with_crossref(v4, source_paths, shelf):
    v4.execute("DELETE FROM file_names WHERE doc_id = ?", (shelf["flagged"][0],))
    v4.execute("UPDATE documents SET title = 'An unrelated paper on wind turbines' WHERE doc_id = ?", (shelf["flagged"][0],))
    v4.commit()
    r = rt.purge_library(v4, source_paths, api(Fake()))
    assert shelf["flagged"][0] in _ids(v4) and shelf["flagged"][1].exists()
    assert [d for d, *_ in r.disagree] == [shelf["flagged"][0]]


def test_purge_offline_and_dry_run(v4, source_paths, shelf, monkeypatch):
    r = rt.purge_library(v4, source_paths, None, dry_run=True)
    assert [(x.doc_id, x.action) for x in r.removed] == [(shelf["named"][0], "would-remove")]   # Crossref not asked
    assert len(_ids(v4)) == 3 and shelf["named"][1].exists()
    assert v4.execute("SELECT count(*) FROM retractions").fetchone()[0] == 0


def test_a_stamped_first_page_is_found_once(v4, source_paths):
    stamped = _put(source_paths.articles_dir, _make_pdf(["RETRACTED " + _words("delta", 200), _words("eps", 200)]))
    ingest_pdfs(v4, source_paths, [source_paths.articles_dir], "articles", jobs=1)
    r = rt.purge_library(v4, source_paths, None)
    assert [(x.doc_id, x.reason) for x in r.removed] == [(stamped[0], "stamp")] and r.scanned == 1


def test_ingest_never_takes_back_a_removed_document(v4, source_paths, shelf):
    data = shelf["named"][1].read_bytes()
    rt.purge_library(v4, source_paths, None)
    _put(source_paths.articles_dir, data)                   # the file turns up again (e.g. a book drive was out)
    r = ingest_pdfs(v4, source_paths, [source_paths.articles_dir], "articles", jobs=1)
    assert r.refused_retracted == 1 and shelf["named"][0] not in _ids(v4)


# --- new downloads ------------------------------------------------------------------

def test_screen_deletes_retracted_downloads_and_refuses_them_again(v4, source_paths):
    folder = source_paths.articles_dir
    named = _put(folder, _make_pdf([_words("one", 200)]), "RETRACTED--Some-paper-about-fuel-cells_2024_Energy.pdf")
    notice = _put(folder, _make_pdf(["Retraction notice to \u201cX\u201d " + _words("two", 50)]), "download (3).pdf")
    flagged = _put(folder, _make_pdf([f"doi:{DOI_RETRACTED} " + _words("three", 200)]),
                   "Model-parameters-identification-of-the-PEMFCs-using-an-imp_2022_International-Jo.pdf")
    sound = _put(folder, _make_pdf([f"doi:{DOI_OK} " + _words("four", 200)]), "A-sound-paper_2024_Energy.pdf")
    named_bytes = named[1].read_bytes()
    r = rt.screen_incoming(v4, folder, "articles", api(Fake()))
    assert {x.name: x.reason for x in r.refused} == {named[1].name: "name", notice[1].name: "stamp",
                                                    flagged[1].name: "crossref"}
    assert not named[1].exists() and not notice[1].exists() and not flagged[1].exists() and sound[1].exists()
    # The same bytes under a new name, and the same name again: refused offline.
    _put(folder, named_bytes, "paper.pdf")
    _put(folder, _make_pdf([_words("other", 200)]), named[1].name)
    again = rt.screen_incoming(v4, folder, "articles", None)
    assert {x.name: x.reason for x in again.refused} == {"paper.pdf": "known", named[1].name: "known"}
    # A re-download of the flagged paper under another name: Crossref's cached answer, offline.
    _put(folder, _make_pdf([f"doi:{DOI_RETRACTED} " + _words("three", 199)]),
         "Model-parameters-identification-of-the-PEMFCs_2022_Intl.pdf")
    assert [x.reason for x in rt.screen_incoming(v4, folder, "articles", None).refused] == ["crossref"]


def test_screen_dry_run_changes_nothing(v4, source_paths):
    named = _put(source_paths.articles_dir, _make_pdf([_words("one", 200)]), "RETRACTED--Some-paper_2024_Energy.pdf")
    r = rt.screen_incoming(v4, source_paths.articles_dir, "articles", None, dry_run=True)
    assert [x.action for x in r.refused] == ["would-refuse"] and named[1].exists()
    assert v4.execute("SELECT count(*) FROM retractions").fetchone()[0] == 0


def test_cli_retracted_offline(v4, source_paths, shelf, monkeypatch, capsys):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    monkeypatch.setenv("STUDYAPP_ROOT", str(source_paths.root))
    monkeypatch.setattr(crossref, "client", lambda **kw: pytest.fail("no client when offline"))
    assert cli.main(["retracted", "--offline", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "1 retracted document(s) would be removed" in out and "offline" in out
    assert "retracted" in cli.LOCKED_COMMANDS


# --- cited papers -------------------------------------------------------------------

def test_acquisitions_leave_out_retracted_papers(acq_library):
    acq_library.execute("INSERT INTO retraction_checks VALUES (?, 1, 'retraction', ?, 'publisher', 'Deep learning', 'now')",
                        (DEEP, DEEP))
    assert {a.doi for a in acquisitions(acq_library, min_citers=3)} == {FCBOOK, EDGEPAPER}
    assert [m.doi for m in retracted_missing(acq_library, 3)] == [DEEP]
