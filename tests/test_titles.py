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
