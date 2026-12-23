"""Dossier: what has been done on a concept, as quotes to cite (use/dossier.py, `studyapp dossier`)."""
import pytest

from studyapp import cli
from studyapp.use.dossier import contribution, dossier, write_dossier
from studyapp.use.export_obsidian import MARKER

MPC, BUILD, VPP, CONTROL, PRED, ROBUST, RL = range(1, 8)
BOOK = "b0" * 32
A = {n: f"{n:02d}" * 32 for n in range(1, 11)}          # articles a1..a10


@pytest.fixture
def library(v4):
    concepts = [(MPC, "model predictive control", 9), (BUILD, "building", 10), (VPP, "virtual power plant", 5),
                (CONTROL, "control", 500), (PRED, "predictive control", 20),
                (ROBUST, "robust model predictive control", 3), (RL, "reinforcement learning", 50)]
    v4.executemany("INSERT INTO concepts VALUES (?, ?, 'article', ?, 'active')", concepts)
    v4.executemany("INSERT INTO concept_labels VALUES (?, ?, 'pref', 1)", [(c, label) for c, label, _ in concepts])
    v4.execute("INSERT INTO concept_labels VALUES (?, 'mpc', 'acronym', 1)", (MPC,))
    v4.executemany("INSERT INTO concept_relations VALUES (?, ?, ?, 1.0)",
                   [(MPC, PRED, "broader"), (ROBUST, MPC, "broader"), (MPC, RL, "related")])

    def doc(doc_id, kind, title, doi=None):
        v4.execute("INSERT INTO documents(doc_id, kind, title, doi, text_status, text_source, ingested_at) "
                   "VALUES (?, ?, ?, ?, 'ok', 'pdf', 'now')", (doc_id, kind, title, doi))

    doc(BOOK, "book", "Predictive Control", "10.9/book")
    ids = []
    for seq in range(4):
        cur = v4.execute("INSERT INTO chunks(doc_id, seq, char_start, char_end, page_start, page_end, n_tokens) "
                         "VALUES (?, ?, 0, 1, ?, ?, 1)", (BOOK, seq, 20 + seq, 20 + seq))
        ids.append(cur.lastrowid)
    v4.execute("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 0.5, 4, 'inferred')",
               (BOOK, MPC))
    v4.executemany("INSERT INTO chunk_concepts VALUES (?, ?, 1, 0.5, 0.5)", [(c, MPC) for c in ids])
    abstracts = {
        1: "Buildings use much energy. This study develops an adaptive MPC for heating. "
           "Results show energy use fell by 18%.",
        4: "We propose a robust controller for offices.",
        5: "Abstract This paper presents a VPP scheduler.",
        9: "Control matters. Plants are slow.",
    }
    dates = {1: ("2026-01-10", None, 2026), 2: ("2026-02-10", None, 2026), 3: ("2026-03-10", None, 2026),
             4: ("2026-04-10", None, 2026), 5: (None, "2025-05-01", 2025), 6: (None, None, 2024),
             7: ("2025-09-01", None, 2025), 8: ("2025-01-01", None, 2025), 9: ("2025-02-01", None, 2025),
             10: ("2026-06-01", None, 2026)}
    keywords = {1: [BUILD], 2: [BUILD, CONTROL], 3: [BUILD, PRED], 4: [BUILD], 5: [VPP, PRED], 6: [VPP, PRED],
                7: [VPP, PRED], 8: [ROBUST, CONTROL], 9: [CONTROL], 10: [BUILD]}
    for n, doc_id in A.items():
        doc(doc_id, "article", f"Title a{n}", f"10.1/a{n}")
        accepted, received, year = dates[n]
        v4.execute("INSERT INTO article_meta(doc_id, journal, year, received, accepted, abstract) VALUES (?, ?, ?, ?, ?, ?)",
                   (doc_id, "Energy and Buildings", year, received, accepted,
                    abstracts.get(n, f"This paper presents method {n}.")))
        v4.executemany("INSERT INTO doc_keywords VALUES (?, ?, ?)",
                       [(doc_id, f"kw{c}", c) for c in [MPC] + keywords[n]])
        v4.executemany("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 1, 0, 'author')",
                       [(doc_id, c) for c in [MPC] + keywords[n]])
    v4.execute("INSERT INTO tag_review VALUES (?, ?, 'reject', 'now')", (A[10], MPC))     # the owner's: not MPC
    v4.executemany("INSERT INTO citations VALUES (?, ?, ?)",
                   [(A[1], "10.9/book", "Maciejowski. Predictive Control."), (A[2], "10.9/book", None),
                    (A[5], "10.9/book", None),
                    (A[1], "10.9/missing", "Rawlings J, Mayne D. Model predictive control: theory and design. 2009."),
                    (A[6], "10.9/missing", None), (A[10], "10.9/missing", None), (A[10], "10.9/other", None),
                    (A[3], "10.9/cached", "ref")])
    v4.execute("INSERT INTO crossref_works(doi, found, title, fetched_at) VALUES ('10.9/cached', 1, 'Cached title', 'now')")
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, doc_id, page_no, score, is_primary) "
               "VALUES (?, 'MPC predicts a plant with a model.', 'mined', ?, 12, 0.7, 1)", (MPC, BOOK))
    v4.execute("INSERT INTO concept_definitions(concept_id, text, source_kind, url, score, is_primary) "
               "VALUES (?, 'A VPP aggregates resources.', 'wikipedia', 'https://en.wikipedia.org/wiki/VPP', 1, 1)", (VPP,))
    v4.commit()
    return v4


def test_contribution_and_finding_sentences():
    assert contribution("Buildings use much energy. This study develops an adaptive MPC. Results show it fell by 18%.") \
        == ("This study develops an adaptive MPC.", "Results show it fell by 18%.")
    assert contribution("Abstract This paper presents a VPP scheduler.") == ("This paper presents a VPP scheduler.", None)
    assert contribution("Control matters. Plants are slow.") == ("Control matters.", None)       # no cue: the first
    assert contribution(None) == (None, None)


def test_a_finding_comes_after_the_contribution():
    text = ("Buildings account for 40% of energy use. This paper proposes a scheduler. "
            "The graded design reduced build time by ~28 %. Experiments confirmed it.")
    assert contribution(text) == ("This paper proposes a scheduler.", "The graded design reduced build time by ~28 %.")
    assert contribution("We propose X. It was found that Y holds.")[1] == "It was found that Y holds."
    assert contribution("Energy use is 40% in buildings. This paper proposes X.")[1] is None


def test_settings_by_the_most_specific_shared_keyword(library):
    d = dossier(library, MPC)
    assert d.articles == 9                                          # a10's tag was rejected by the owner
    by = {s.label: [q.doc_id for q in s.quotes] for s in d.settings}
    assert list(by) == ["building", "virtual power plant", "control", "Other settings"]
    assert by["building"] == [A[4], A[3], A[2], A[1]]               # newest first; a2 under building, not control
    assert by["virtual power plant"] == [A[7], A[5], A[6]]          # accepted, else received, else year
    assert by["control"] == [A[9], A[8]] and by["Other settings"] == []
    assert all(s.label != "predictive control" for s in d.settings)  # the broader concept is no setting


def test_a_quote_carries_its_citation(library):
    q = next(q for s in dossier(library, MPC).settings for q in s.quotes if q.doc_id == A[1])
    assert (q.contribution, q.finding) == ("This study develops an adaptive MPC for heating.",
                                           "Results show energy use fell by 18%.")
    assert (q.title, q.journal, q.year, q.doi) == ("Title a1", "Energy and Buildings", 2026, "10.1/a1")


def test_header_related_concepts_definition_and_book(library):
    d = dossier(library, MPC)
    assert d.definition == "MPC predicts a plant with a model." and d.source == "Predictive Control, p. 12"
    assert [c for c, _ in d.broader] == [PRED] and [c for c, _ in d.narrower] == [ROBUST]
    assert [c for c, _ in d.related] == [RL]
    assert d.book.doc_id == BOOK and d.book.pages == (20, 23)
    vpp = dossier(library, VPP)
    assert vpp.definition == "A VPP aggregates resources." and vpp.source == "https://en.wikipedia.org/wiki/VPP"


def test_most_cited_by_these_articles(library):
    cited = dossier(library, MPC).cited
    assert [(c.doi, c.count) for c in cited] == [("10.9/book", 3), ("10.9/missing", 2), ("10.9/cached", 1)]
    assert cited[0].doc_id == BOOK and cited[0].label == "Predictive Control"
    assert cited[1].doc_id is None and cited[1].label.startswith("Rawlings J, Mayne D.")
    assert cited[2].label == "Cached title"                         # the Crossref cache, already local


def test_cited_works_titles_are_clean_and_journals_left_out(library):
    """A cached Crossref title's markup goes; a journal's own DOI (papers' DOIs cut back to
    it, as for the Cochrane reviews) is not a work to read."""
    library.execute("UPDATE crossref_works SET title = 'Cached <i>title</i> &amp; more' WHERE doi = '10.9/cached'")
    library.execute("INSERT INTO crossref_works(doi, found, title, type, fetched_at) "
                    "VALUES ('10.9/other', 1, 'A Journal', 'journal', 'now')")
    library.commit()
    cited = {c.doi: c for c in dossier(library, MPC).cited}
    assert cited["10.9/cached"].label == "Cached title & more"
    assert "10.9/other" not in cited


def test_a_ghost_doi_is_not_among_the_works_cited(library, monkeypatch):
    from studyapp.corpus import crossref
    monkeypatch.setattr(crossref, "GHOST_DOIS", frozenset({"10.9/missing"}))
    assert "10.9/missing" not in {c.doi for c in dossier(library, MPC).cited}


def test_a_copy_of_an_article_counts_once(library):
    copy = "c1" * 32                                                # the same paper twice (one DOI): 173 such in the library
    library.execute("INSERT INTO documents(doc_id, kind, title, doi, text_status, text_source, ingested_at) "
                    "VALUES (?, 'article', 'Title a1', '10.1/A1', 'ok', 'pdf', 'now')", (copy,))
    library.execute("INSERT INTO article_meta(doc_id, journal, year, accepted, abstract) "
                    "VALUES (?, 'Energy and Buildings', 2026, '2026-01-10', 'Copy.')", (copy,))
    library.executemany("INSERT INTO doc_keywords VALUES (?, ?, ?)", [(copy, "kw1", MPC), (copy, "kw2", BUILD)])
    library.execute("INSERT INTO citations VALUES (?, '10.9/missing', NULL)", (copy,))
    d = dossier(library, MPC)
    assert d.articles == 9
    assert [q.doc_id for q in d.settings[0].quotes] == [A[4], A[3], A[2], A[1]]
    assert [(c.doi, c.count) for c in d.cited][:2] == [("10.9/book", 3), ("10.9/missing", 2)]


def test_related_both_ways_listed_once(library):
    library.execute("INSERT INTO concept_relations VALUES (?, ?, 'related', 1.0)", (RL, MPC))   # stored both ways
    assert [c for c, _ in dossier(library, MPC).related] == [RL]


def test_rejecting_one_copy_rejects_the_paper(library):
    copy = "c1" * 32
    library.execute("INSERT INTO documents(doc_id, kind, title, doi, text_status, text_source, ingested_at) "
                    "VALUES (?, 'article', 'Title a1', '10.1/A1', 'ok', 'pdf', 'now')", (copy,))
    library.execute("INSERT INTO doc_keywords VALUES (?, 'kw1', ?)", (copy, MPC))
    library.execute("INSERT INTO tag_review VALUES (?, ?, 'reject', 'now')", (A[1], MPC))
    d = dossier(library, MPC)
    assert d.articles == 8 and copy not in [q.doc_id for s in d.settings for q in s.quotes]


def test_concepts_without_a_note_get_their_own_file(library, tmp_path):
    library.executemany("INSERT INTO concepts VALUES (?, ?, 'article', 1, 'candidate')",
                        [(8, "u3si2 al fuel"), (9, "u3si2/al fuel")])            # the same safe name
    one, _ = write_dossier(library, dossier(library, 8), tmp_path)
    two, _ = write_dossier(library, dossier(library, 9), tmp_path)
    assert one != two and one.exists() and two.exists()


def test_an_owners_file_is_never_overwritten(library, source_paths, monkeypatch, capsys, tmp_path):
    mine = tmp_path / "dossiers" / "Model predictive control.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("my own notes\n", encoding="utf-8")
    assert write_dossier(library, dossier(library, MPC), tmp_path)[1] == "skipped"
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    assert cli.main(["dossier", "MPC", "--vault", str(tmp_path)]) == 1
    assert "your own file" in capsys.readouterr().out and mine.read_text(encoding="utf-8") == "my own notes\n"


def test_the_note(library, tmp_path):
    vault = tmp_path / "notes"
    path, status = write_dossier(library, dossier(library, MPC), vault)
    assert status == "written" and path == vault / "dossiers" / "Model predictive control.md"
    text = path.read_text(encoding="utf-8")
    assert "## Building (4 articles)" in text and "## Virtual power plant (3 articles)" in text
    assert '- "This study develops an adaptive MPC for heating." "Results show energy use fell by 18%."' in text
    assert "Title a1, Energy and Buildings, 2026, [doi:10.1/a1](https://doi.org/10.1/a1)" in text
    assert "[note](../articles/" in text and "[Predictive control](../concepts/" in text
    assert "not in library" in text and "[Predictive Control](../books/" in text
    assert "## Other settings" not in text                          # empty: left out
    path.write_text(text + "\nmy synthesis\n", encoding="utf-8")
    _, status = write_dossier(library, dossier(library, MPC), vault)
    assert status == "unchanged" and path.read_text(encoding="utf-8").endswith("my synthesis\n") and MARKER in text


def test_cli_dossier(library, source_paths, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    vault = tmp_path / "notes"
    assert cli.main(["dossier", "MPC", "--vault", str(vault)]) == 0          # any label or acronym
    out = capsys.readouterr().out
    assert (vault / "dossiers" / "Model predictive control.md").exists() and "9 articles" in out
    assert cli.main(["dossier", "no such thing", "--vault", str(vault)]) == 1
    assert "dossier" not in cli.LOCKED_COMMANDS
