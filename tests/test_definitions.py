import hashlib
import io
import json
import urllib.error
import urllib.parse

import pytest

from studyapp.corpus.vectors import build_index, update_terms
from studyapp.vocab import wikipedia
from studyapp.vocab.build import build_vocab, find_concept
from studyapp.vocab.define import build_concept_profiles, build_definitions, definitions_of
from studyapp.vocab.definitions import Candidate, LabelIndex, best, candidate, clean_page_text, sentences
from studyapp.vocab.profiles import load_profiles

LABELS = LabelIndex({"model predictive control": 1, "mpc": 1, "supercapacitor": 2, "digital twin": 3,
                     "membrane": 4, "hybrid control": 5, "nyquist plot": 6})


@pytest.mark.parametrize("sentence, expected", [
    ("Model predictive control (MPC) is an advanced control method that solves an optimization problem.",
     (1, "copula", 1.0, False)),
    ("MPC is an advanced control method that solves an optimization problem at each step.", (1, "copula", 1.0, True)),
    ("Supercapacitors are electrochemical energy storage devices that store charge at the interface.",
     (2, "copula", 1.0, False)),
    ("Digital twins, which are virtual replicas of physical assets, are spreading in industry.",
     (3, "appositive", 1.0, False)),
    ("A controller that optimizes over a receding horizon is called model predictive control.",
     (1, "naming", 1.0, False)),
    # "The X is ..." is usually the paper's own object; evaluative openers say how good, not what.
    ("The membrane is a square measuring 100 mm by 100 mm on each of its sides.", (4, "copula", 0.6, False)),
    ("Hybrid control is a promising approach for the energy management of fuel cell vehicles.",
     (5, "copula", 0.5, False)),
    ("Supercapacitors are devices that store charge between −5 °C and 60 °C, never ≤ −30 °C or − below.",
     (2, "copula", 1.0, False)),                                     # minus signs are prose, not an equation
])
def test_definition_shapes(sentence, expected):
    assert candidate(sentence, LABELS) == expected


@pytest.mark.parametrize("sentence", [
    "Nyquist plots are fitted using the equivalent circuit model in the commercial software.",   # passive
    "Supercapacitors are compact, inexpensive, and reliable, but their integration is complex.",  # no class
    "Model predictive control is used in this paper to regulate the stack temperature.",          # self
    "Model predictive control is an approach whose results are shown in Fig. 4 for all cases.",   # figure
    "model predictive control is an advanced control method that solves an optimization problem.",  # fragment
    "Supercapacitors store energy and are used widely in many vehicles and buses today.",           # no copula
    "Supercapacitors are devices whose capacitance is listed in Reference 14 with the deviations.",   # footnote
    "Model predictive control is defined as 푸 = 학(푸) + 핝 with zero initial condition here.",  # equation
])
def test_not_definitions(sentence):
    assert candidate(sentence, LABELS) is None


def test_page_cleaning_and_sentences():
    page = ("* Corresponding author.\nE-mail address: x@y.org\nMPC is a control method [3,4]. "
            "It was used by Smith et al. (2020) for e.g. fuel cells. Next sentence (Smith, 2019).")
    text = clean_page_text(page)
    assert "Corresponding" not in text and "@" not in text and "[3" not in text
    assert sentences(text) == ["MPC is a control method.",
                               "It was used by Smith et al. for e.g. fuel cells.", "Next sentence."]


def test_best_keeps_distinct_positive_candidates():
    def cand(text, score, vec):
        return Candidate(1, text, "d", 1, "copula", 20, 1.0, False, vec, score)
    a = cand("a", 0.9, {1: 1.0})
    a2 = cand("a again", 0.8, {1: 1.0})          # same content as a: dropped
    b = cand("b", 0.5, {2: 1.0})
    z = cand("z", 0.0, {3: 1.0})                 # far from the profile: never kept
    assert [c.text for c in best([z, b, a2, a])] == ["a", "b"]


# --- Wikipedia -----------------------------------------------------------------

PAGES = {
    "Fuel cell": {"pageid": 1, "lastrevid": 11, "fullurl": "https://en.wikipedia.org/wiki/Fuel_cell",
                  "extract": "A fuel cell is an electrochemical cell that converts the chemical energy of hydrogen "
                             "fuel and oxygen into electricity through a pair of redox reactions.\nSecond paragraph."},
    "Mercury": {"pageid": 2, "lastrevid": 22, "extract": "Mercury may refer to:", "pageprops": {"disambiguation": ""}},
}
RENAMES = {"normalized": [{"from": "fuel cell", "to": "Fuel cell"}], "redirects": [{"from": "Fuel cells", "to": "Fuel cell"}]}


class FakeOpener:
    def __init__(self, fail_first: int = 0):
        self.calls, self.fail_first = 0, fail_first

    def __call__(self, req, timeout=None):
        self.calls += 1
        assert "StudyAppV4" in req.get_header("User-agent")
        if self.calls <= self.fail_first:
            raise urllib.error.HTTPError(req.full_url, 429, "slow down", {"Retry-After": "0"}, None)
        titles = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)["titles"][0].split("|")
        pages = []
        for t in titles:
            final = next((r["to"] for r in RENAMES["normalized"] + RENAMES["redirects"] if r["from"] == t), t)
            pages.append({"title": final, **PAGES[final]} if final in PAGES else {"title": t, "missing": True})
        body = json.dumps({"query": {**RENAMES, "pages": pages}}).encode()
        resp = io.BytesIO(body)
        resp.__enter__ = lambda *a: resp
        return resp


def test_fetch_follows_redirects_and_flags_disambiguation(v4, monkeypatch):
    monkeypatch.setattr(wikipedia, "INITIAL_BACKOFF", 0.0)
    opener = FakeOpener(fail_first=1)
    client = wikipedia.Client(min_interval=0.0, opener=opener)
    got = wikipedia.cached_pages(v4, ["fuel cell", "Fuel cells", "Mercury", "Nonexistent thing"], client)
    assert got["fuel cell"].title == got["fuel cells"].title == "Fuel cell"
    assert got["fuel cell"].revid == 11 and got["mercury"].disambiguation
    assert got["nonexistent thing"].title is None
    assert wikipedia.first_paragraph(got["fuel cell"].extract).endswith("redox reactions.")
    assert opener.calls == 2                                        # one 429, then one batch
    again = wikipedia.cached_pages(v4, ["Fuel cell", "Mercury"], client)
    assert opener.calls == 2 and again["mercury"].disambiguation    # from the cache


# --- end to end --------------------------------------------------------------

MPC_DEF = ("Model predictive control is an advanced control method that solves an optimization problem "
           "over a receding horizon at every sampling step of the fuel cell system.")
TWIN_DEF = ("Digital twins are virtual replicas that mirror physical fuel cell assets in real time "
            "using streams of sensor data and models.")
FILLER = ("The hydrogen fuel cell stack converts chemical energy into electricity with an electrochemical "
          "reaction of hydrogen and oxygen, and its temperature and humidity are regulated by a controller.")


def _doc(conn, doc_id, kind, keywords, pages):
    text = "\f".join(pages)
    conn.execute("INSERT INTO documents(doc_id, kind, text_status, text_source, ingested_at) "
                 "VALUES (?, ?, 'ok', 'pdf', 'now')", (doc_id, kind))
    conn.execute("INSERT INTO doc_text VALUES (?,?,?)", (doc_id, hashlib.sha256(text.encode()).hexdigest(), text))
    conn.executemany("INSERT INTO pages VALUES (?,?,?)", [(doc_id, i, p) for i, p in enumerate(pages, 1)])
    conn.executemany("INSERT INTO doc_keywords(doc_id, raw_keyword) VALUES (?,?)", [(doc_id, k) for k in keywords])


def test_build_definitions_end_to_end(v4, source_paths, tmp_path):
    kws = ["Model predictive control", "Digital twin", "Fuel cell"]
    _doc(v4, "a" * 64, "article", kws, [FILLER, MPC_DEF + " " + FILLER])
    _doc(v4, "b" * 64, "article", kws, [FILLER + " " + MPC_DEF])
    _doc(v4, "c" * 64, "article", kws, [FILLER, TWIN_DEF])
    _doc(v4, "d" * 64, "book", [], ["Syntax of Dutch word order and clause structure.", FILLER])
    for i in range(2):                     # the index keeps stems in >= 3 documents
        _doc(v4, f"e{i}" * 32, "book", [], ["Dutch syntax: the word order of the Dutch language."])
    v4.commit()
    update_terms(v4, jobs=1)
    index_dir = tmp_path / "vectors"
    build_index(v4, index_dir)
    build_vocab(v4)
    twin = find_concept(v4, "digital twin")
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, is_primary) "
               "VALUES (?, 'My own words.', 'manual', 0)", (twin,))
    v4.commit()

    topics = tmp_path / "wiki_topics"
    topics.mkdir()
    (topics / "model_predictive_control.txt").write_text(
        "Model predictive control (MPC) is an advanced method of process control.\nMore.", encoding="utf-8")
    (topics / "syntax_of_dutch.txt").write_text(
        "Dutch syntax is the arrangement of words and phrases in the Dutch language, notably its word order.\nMore.",
        encoding="utf-8")

    assert wikipedia.import_topics(v4, topics) == 2
    client = wikipedia.Client(min_interval=0.0, opener=FakeOpener())
    r = build_definitions(v4, source_paths.db, index_dir, jobs=1, client=client, log=lambda *a: None)
    assert (r.active, r.mined_concepts, r.defined) == (3, 2, 3)
    assert (r.profiles.topics_by_label, r.profiles.wiki_concepts) == (1, 1)     # profiles ran first
    assert r.primary == {"mined": 1, "manual": 1, "wikipedia": 1}

    mpc = definitions_of(v4, find_concept(v4, "model predictive control"))
    assert mpc[0].is_primary and mpc[0].source_kind == "mined" and mpc[0].text == MPC_DEF
    assert mpc[0].page_no in (1, 2) and any(d.source_kind == "wikipedia" for d in mpc)   # topic lead kept as fallback
    assert definitions_of(v4, twin)[0].text == "My own words."                           # manual wins, untouched
    fc = definitions_of(v4, find_concept(v4, "fuel cell"))
    assert fc[0].source_kind == "wikipedia" and fc[0].url.endswith("/Fuel_cell") and "redox" in fc[0].text
    dutch = v4.execute("SELECT concept_id, status FROM concepts WHERE source = 'wikipedia'").fetchall()
    assert len(dutch) == 1 and dutch[0][1] == "active"
    assert dutch[0][0] in load_profiles(index_dir).row                                  # profile saved

    # Unchanged inputs: skipped. Forced and offline: the Wikipedia concept keeps its id; manual still there.
    assert build_definitions(v4, source_paths.db, index_dir, jobs=1, client=client).skipped
    r2 = build_definitions(v4, source_paths.db, index_dir, wiki=False, force=True, jobs=1,
                           log=lambda *a: None)
    assert r2.defined == 3 and r2.requests == 0                                         # fuel cell from the cache
    assert v4.execute("SELECT concept_id FROM concepts WHERE source = 'wikipedia'").fetchone()[0] == dutch[0][0]
    assert v4.execute("SELECT count(*) FROM concept_definitions WHERE source_kind = 'manual'").fetchone()[0] == 1

    # The topic folder deleted (legacy cleanup): the topics are in the database, nothing is lost.
    for f in topics.iterdir():
        f.unlink()
    topics.rmdir()
    r3 = build_concept_profiles(v4, index_dir, force=True, log=lambda *a: None)
    assert r3.wiki_concepts == 1 and r3.topics == 2
    assert v4.execute("SELECT concept_id FROM concepts WHERE source = 'wikipedia'").fetchone()[0] == dutch[0][0]

    # No topics at all, yet Wikipedia concepts exist: refused rather than deleting them.
    from studyapp.vocab.define import NoTopics
    v4.execute("DELETE FROM wiki_topics")
    v4.commit()
    with pytest.raises(NoTopics):
        build_concept_profiles(v4, index_dir, force=True, log=lambda *a: None)
    assert v4.execute("SELECT count(*) FROM concepts WHERE source = 'wikipedia'").fetchone()[0] == 1


def test_profiles_stand_alone_and_define_follows_them(v4, source_paths, tmp_path, monkeypatch):
    """`profiles` is what `tag` needs; `define` reruns only when the profiles
    (vocabulary, index, topics) changed, and brings them up to date itself,
    building the article profiles once per run either way (~3 min each)."""
    from studyapp import db
    from studyapp.vocab import define
    from studyapp.vocab.define import STAGE, profiles_current
    builds = []
    real_build = define.build_profiles
    monkeypatch.setattr(define, "build_profiles", lambda *a, **k: builds.append(1) or real_build(*a, **k))
    for i, doc in enumerate("abc"):
        _doc(v4, doc * 64, "article", ["Model predictive control", "Fuel cell"], [FILLER, MPC_DEF])
    v4.commit()
    update_terms(v4, jobs=1)
    index_dir = tmp_path / "vectors"
    build_index(v4, index_dir)
    build_vocab(v4)
    topics = tmp_path / "t"
    topics.mkdir()
    (topics / "fuel_cell.txt").write_text("A fuel cell converts chemical energy.", encoding="utf-8")
    assert wikipedia.import_topics(v4, topics) == 1

    assert not profiles_current(v4)
    assert not build_concept_profiles(v4, index_dir, log=lambda *a: None).skipped
    assert profiles_current(v4) and db.get_fingerprint(v4, STAGE) is None   # tag may run; no definitions yet
    assert build_concept_profiles(v4, index_dir).skipped
    builds.clear()
    r = build_definitions(v4, source_paths.db, index_dir, wiki=False, jobs=1, log=lambda *a: None)
    assert r.profiles.skipped and not r.skipped                               # profiles reused, not rebuilt
    assert len(builds) == 1                                                   # define's own article side
    assert build_definitions(v4, source_paths.db, index_dir, wiki=False, jobs=1).skipped

    (topics / "fuel_cell.txt").write_text("Edited.", encoding="utf-8")       # an edited topic...
    assert wikipedia.import_topics(v4, topics) == 1
    assert not profiles_current(v4)                                          # ...makes the profiles stale
    builds.clear()
    r = build_definitions(v4, source_paths.db, index_dir, wiki=False, jobs=1, log=lambda *a: None)
    assert not r.profiles.skipped and not r.skipped and profiles_current(v4)
    assert len(builds) == 1                                                   # the profiles stage's, reused


def test_redirected_and_list_pages_are_not_definitions():
    page = lambda title, extract: wikipedia.WikiPage("q", title, 1, 1, "u", extract, False)  # noqa: E731
    smc = page("Sliding mode control", "In control systems, sliding mode control (SMC) is a nonlinear control method.")
    assert not wikipedia._about("sliding mode observer", smc)                       # redirect to something else
    observer = page("State observer", "In control theory, a state observer or state estimator is a system.")
    assert wikipedia._about("state estimation", observer)                           # same stems: fine
    assert wikipedia._usable(observer)
    assert not wikipedia._usable(page("Nitrogen oxide", "Nitrogen oxide may refer to a binary compound of oxygen."))


def test_dense_citation_pages_stay_fast():
    import time
    cites = "; ".join(f"Xing and Gao, 20{10 + i % 9}{'abcde'[i % 5]}" for i in range(40))
    page = (f"Remanufacturing: ({cites}, and others). Model predictive control is a method (Smith et al., 2007). "
            "Refs. Smith J, et al. Title. J. Smith K, et al. Other. ") * 30
    t = time.time()
    text = clean_page_text(page)
    sentences(text)
    assert time.time() - t < 0.5
    assert "(Smith et al., 2007)" not in text and "Xing and Gao" in text   # unclosed-by-year list kept, but fast


def test_scan_order_does_not_depend_on_workers(v4, source_paths):
    for i in range(6):
        _doc(v4, f"{i}" * 64, "article", [], [MPC_DEF, TWIN_DEF])
    v4.commit()
    labels = {"model predictive control": 1, "digital twin": 2}
    from studyapp.vocab.definitions import scan_library
    docs = [f"{i}" * 64 for i in range(6)]
    one = scan_library(source_paths.db, labels, docs, jobs=1, batch=1)
    two = scan_library(source_paths.db, labels, docs, jobs=2, batch=1)
    assert one == two and [r[2] for r in one] == [d for d in docs for _ in range(2)]


class _Resp:
    """A response whose body read fails (or succeeds) as given."""
    def __init__(self, outcome):
        self.outcome = outcome

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def test_wikipedia_client_survives_failures_while_reading(monkeypatch):
    """Errors raised while the body is read are not URLError: they escaped the
    client and would have thrown away define's whole page scan."""
    import http.client
    import urllib.error
    slept = []
    monkeypatch.setattr(wikipedia.time, "sleep", slept.append)
    failures = [ConnectionResetError(10054, "reset by peer"), http.client.IncompleteRead(b"{", 100),
                UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), TimeoutError("read timed out")]
    for exc in failures:                                    # always failing: None after every attempt
        client = wikipedia.Client(min_interval=0.0, opener=lambda req, timeout, e=exc: _Resp(e))
        assert client.get({"action": "query"}) is None and client.requests == wikipedia.MAX_ATTEMPTS
    outcomes = iter([ConnectionResetError(10054, "reset"), b'{"ok": 1}'])   # failing once: retried
    client = wikipedia.Client(min_interval=0.0, opener=lambda req, timeout: _Resp(next(outcomes)))
    assert client.get({"action": "query"}) == {"ok": 1} and client.requests == 2

    slept.clear()                                           # a huge Retry-After is capped
    def throttled(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "86400"}, None)
    assert wikipedia.Client(min_interval=0.0, opener=throttled).get({"action": "query"}) is None
    assert slept == [wikipedia.MAX_RETRY_AFTER] * (wikipedia.MAX_ATTEMPTS - 1)
