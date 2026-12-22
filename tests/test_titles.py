import pymupdf
import pytest
from test_pdf import _make_pdf, _put, _words

from studyapp.ingest.names import refresh_titles
from studyapp.ingest.pdf import ingest_pdfs
from studyapp.ingest.titles import clean_meta_title, fill_missing_titles, first_page_title
from studyapp.prep.common import record_name


@pytest.mark.parametrize("raw, expected", [
    ("Airimagination; Extending the Airline Business Boundaries",
     "Airimagination: Extending the Airline Business Boundaries"),
    ("  Lean   Safety ", "Lean Safety"),
    ("Untitled", None), ("Microsoft Word - chapter1.docx", None), ("book_final.indd", None),
    ("", None), (None, None), ("12", None), ("a" * 64, None),
])
def test_clean_meta_title(raw, expected):
    assert clean_meta_title(raw) == expected


@pytest.mark.parametrize("text, expected", [
    ("Nanofluids \nNanofluids provides insight to the mathematical, numerical, and experimental methodologies of the \n",
     "Nanofluids"),
    ("Cover: The Other Side of Safety: Moving from Results-Based to Behavior-Based Safety, by Robert Palmer, "
     "published by CRC Press.\n\fThe Other Side of Safety\nThe problem with the way the safety industry functions "
     "is three-fold: (1)\n", "The Other Side of Safety"),
    ("Green Technologies for Waste \nManagement \nProper waste disposal is still a serious concern worldwide. "
     "This book addresses\n", "Green Technologies for Waste Management"),
    ("HEAT TRANSFER \nENHANCEMENT \nAND ENERGY \nCONSERVATION \n\n\nHEAT TRANSFER\n",
     "Heat Transfer Enhancement and Energy Conservation"),
    ("Clean Combustion Technologies \n\nEnergy, Combustion and the Environment \n", "Clean Combustion Technologies"),
    ("\f\f \n \n12\n", None),
])
def test_first_page_title(text, expected):
    assert first_page_title(text) == expected


def _pdf_with_title(pages, title):
    doc = pymupdf.open(stream=_make_pdf(pages), filetype="pdf")
    doc.set_metadata({"title": title})
    data = doc.tobytes()
    doc.close()
    return data


def test_fill_keeps_titles_through_reextraction_and_yields_to_a_real_name(v4, source_paths):
    books = source_paths.books_dir
    with_meta, _ = _put(books, _pdf_with_title([_words("alpha", 300)], "Polymer Yearbook 16"))
    no_meta, _ = _put(books, _make_pdf(["NAKED SAFETY", _words("beta", 300)]))
    ingest_pdfs(v4, source_paths, [books], "books", jobs=1)
    assert v4.execute("SELECT count(*) FROM documents WHERE title IS NULL").fetchone()[0] == 2

    dry = fill_missing_titles(v4, source_paths, dry_run=True)
    assert len(dry.filled) == 2 and v4.execute("SELECT count(*) FROM derived_titles").fetchone()[0] == 0

    r = fill_missing_titles(v4, source_paths)
    assert sorted((d, s) for d, s, _ in r.filled) == sorted([(with_meta, "pdf-metadata"), (no_meta, "first-page")])
    title = lambda d: v4.execute("SELECT title FROM documents WHERE doc_id = ?", (d,)).fetchone()[0]  # noqa: E731
    assert title(with_meta) == "Polymer Yearbook 16"
    assert title(no_meta) == "Naked Safety"

    ingest_pdfs(v4, source_paths, [books], "books", jobs=1, force=True)      # re-extraction keeps it
    assert title(with_meta) == "Polymer Yearbook 16"

    record_name(v4, with_meta, "books", "Polymer Yearbook 16 (Pethrick).pdf")  # a real name wins
    refresh_titles(v4)
    assert title(with_meta) == "Polymer Yearbook 16 (Pethrick)"


# --- full article titles from PDF metadata ------------------------------------------

CUT = "Ultrathin-composite-Al2O3-LiAlO2-coating-on-trunca_2025_Journal-of-Power-Sou.pdf"
FULL = "Ultrathin composite Al2O3/LiAlO2 coating on truncated octahedral LiNi0.5Mn1.5O4 cathodes"


@pytest.mark.parametrize("name, title, expected", [
    (CUT, FULL, True),
    ("Effect-of-Catalyst-Layer-Components-Degradation-_2024_Int-J", "Effect of Catalyst Layer Components "
     "Degradation on Mass Transport in PEM Fuel Cell", True),
    (CUT, "Journal of Power Sources", False),                       # the journal, not the paper
    (CUT, "Ultrathin coatings", False),                              # shorter than the name: not its full title
    ("Internal Swelling Reactions in Concrete", "Internal Swelling Reactions in Concrete: A Guide", False),  # not a download name
])
def test_completes(name, title, expected):
    from studyapp.ingest.identity import clean_title, completes
    assert completes(clean_title(name), title) is expected


def test_article_titles_complete_cut_names_and_survive_reingest(v4, source_paths):
    from studyapp.ingest.titles import fill_article_titles
    arts = source_paths.articles_dir
    good, _ = _put(arts, _pdf_with_title([_words("gamma", 300)], FULL))
    junk, _ = _put(arts, _pdf_with_title([_words("delta", 300)], "Journal of Power Sources"))
    bare, _ = _put(arts, _make_pdf([_words("eps", 300)]))
    for sha, name in ((good, CUT), (junk, "Mass-transport-in-gas-diffusion-layers-of-PEM-fuel-c_2024_Journal-of-Power.pdf"),
                      (bare, "Hydrogen-crossover-through-thin-membranes-under-dyna_2023_Int-J-Hydrogen-En.pdf")):
        record_name(v4, sha, "articles", name)
    ingest_pdfs(v4, source_paths, [arts], "articles", jobs=1)
    title = lambda d: v4.execute("SELECT title FROM documents WHERE doc_id = ?", (d,)).fetchone()[0]  # noqa: E731
    assert title(good) == CUT.removesuffix(".pdf")

    dry = fill_article_titles(v4, source_paths, dry_run=True)
    assert [d for d, _, _ in dry.completed] == [good] and title(good) == CUT.removesuffix(".pdf")

    r = fill_article_titles(v4, source_paths)
    assert [d for d, _, _ in r.completed] == [good] and [d for d, _, _ in r.disagree] == [junk] and r.no_metadata == 1
    assert title(good) == FULL and title(junk).startswith("Mass-transport")
    assert fill_article_titles(v4, source_paths).unchanged == 3            # read once per text

    refresh_titles(v4)                                                     # a name refresh keeps the full title
    ingest_pdfs(v4, source_paths, [arts], "articles", jobs=1, force=True)  # so does re-extraction
    assert title(good) == FULL

    # The PDF moved away: --force must not take the full title back to the cut name.
    (arts / f"{good}.pdf").rename(source_paths.root / "elsewhere.pdf")
    r = fill_article_titles(v4, source_paths, force=True)
    assert r.missing_pdf == 1 and good not in [d for d, _, _ in r.completed] and title(good) == FULL
    assert v4.execute("SELECT count(*) FROM derived_titles WHERE doc_id = ?", (good,)).fetchone()[0] == 1


# --- titles the owner sets (`meta --title`) --------------------------------------------

def test_an_owner_title_survives_refresh_reextraction_and_titles_force(v4, source_paths):
    """A cut download name ('Constrained-model-predictive-control--Stability-and-optimalit_2000_Automatic')
    or a wrong one stays only until the owner sets the title (2026-12-21)."""
    from studyapp.ingest.names import set_owner_title
    from studyapp.ingest.titles import fill_article_titles
    arts = source_paths.articles_dir
    sha, _ = _put(arts, _pdf_with_title([_words("gamma", 300)], FULL))
    record_name(v4, sha, "articles", CUT)
    ingest_pdfs(v4, source_paths, [arts], "articles", jobs=1)
    title = lambda: v4.execute("SELECT title FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0]  # noqa: E731

    assert set_owner_title(v4, sha, "  My   own title ") == "My own title"
    assert title() == "My own title"
    refresh_titles(v4)
    fill_article_titles(v4, source_paths, force=True)                    # would complete the cut name
    ingest_pdfs(v4, source_paths, [arts], "articles", jobs=1, force=True)
    assert title() == "My own title"

    assert set_owner_title(v4, sha, "reset") == FULL                      # back to what the library derives
    assert title() == FULL


def test_an_owner_title_cannot_be_empty(v4):
    from studyapp.ingest.names import set_owner_title
    with pytest.raises(ValueError):
        set_owner_title(v4, "a" * 64, "   ")


def test_an_owner_title_set_while_ingest_runs_is_kept(v4, source_paths, monkeypatch):
    """meta takes no run lock: ingest must not write back a title from its snapshot."""
    import studyapp.ingest.pdf as pdf
    from studyapp.ingest.names import set_owner_title
    arts = source_paths.articles_dir
    sha, _ = _put(arts, _make_pdf([_words("plain", 300)]))
    record_name(v4, sha, "articles", CUT)
    ingest_pdfs(v4, source_paths, [arts], "articles", jobs=1)
    real = pdf._extract_all

    def racing(*args, **kw):
        for ex in real(*args, **kw):
            set_owner_title(v4, sha, "Late title")
            yield ex

    monkeypatch.setattr(pdf, "_extract_all", racing)
    ingest_pdfs(v4, source_paths, [arts], "articles", jobs=1, force=True)
    assert v4.execute("SELECT title FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0] == "Late title"


def test_cli_meta_title(v4, source_paths, monkeypatch, capsys):
    from studyapp import cli
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    arts = source_paths.articles_dir
    sha, _ = _put(arts, _make_pdf([_words("plain", 300)]))
    record_name(v4, sha, "articles", CUT)
    ingest_pdfs(v4, source_paths, [arts], "articles", jobs=1)
    assert cli.main(["meta", sha[:12], "--title", "Ultrathin coatings: the full title"]) == 0
    assert "title: Ultrathin coatings: the full title (set by you)" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="empty"):
        cli.main(["meta", sha[:12], "--title", " "])
    assert cli.main(["meta", sha[:12], "--title", "reset"]) == 0
    assert f"title: {CUT.removesuffix('.pdf')}\n" in capsys.readouterr().out
