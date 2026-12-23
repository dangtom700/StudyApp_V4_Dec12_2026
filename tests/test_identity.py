import pytest

from studyapp.ingest.identity import clean_doi, clean_title, find_article_doi, page1_doi


@pytest.mark.parametrize("name, title", [
    ("Internal Swelling Reactions in Concrete_26_11_03_19_07_20.pdf", "Internal Swelling Reactions in Concrete"),
    ("Syntax of Dutch_26_11_22_12_19_06 (1).pdf", "Syntax of Dutch"),
    ("Syntax of Dutch (2)_26_11_22_12_19_06.pdf", "Syntax of Dutch"),
    ("Discourse Analysis (1).pdf", "Discourse Analysis"),
    ("--Conjugated-electrochemically-stable_2023_Journal-of-Ener.pdf", "--Conjugated-electrochemically-stable_2023_Journal-of-Ener"),
    ("Chapter 3 (Fuel Cells).pdf", "Chapter 3 (Fuel Cells)"),          # a real parenthetical stays
    ("no extension", "no extension"),
])
def test_clean_title(name, title):
    assert clean_title(name) == title


def test_doi_cleanup():
    assert clean_doi("10.1016/S0013-4686(24)00377-3).") == "10.1016/S0013-4686(24)00377-3"
    assert find_article_doi("Funding 10.13039/501100001809 article https://doi.org/10.1016/j.x.2024.1.") == "10.1016/j.x.2024.1"


def test_a_doi_cut_by_a_line_break_or_ending_in_junk_is_not_page_1s():
    """Seen on the real library (2026-12-19): `10.1115/1.1648308#` kept the paper on the
    acquisition list; a dataset link broken after `j.jbusres.` became the article's DOI."""
    assert clean_doi("10.1115/1.1648308#") == "10.1115/1.1648308"
    assert find_article_doi("@DOI: 10.1115/1.1648308#\n1\nIntroduction") == "10.1115/1.1648308"
    page = "Dataset link: https://doi.org/10.1016/j.jbusres.\n2026.116609\nhttps://doi.org/10.1016/j.jbusres.2026.116500"
    assert find_article_doi(page) == "10.1016/j.jbusres.2026.116500"
    assert find_article_doi("https://doi.org/10.1038/s41567-\n025-1234") is None


@pytest.mark.parametrize("page, doi", [
    ("Attention Is All You Need\narXiv:1706.03762v7  [cs.CL]  2 Aug 2023", "10.48550/arxiv.1706.03762"),
    ("arXiv:hep-th/9901001v2 [hep-th] 4 Jan 1999", "10.48550/arxiv.hep-th/9901001"),
    ("arXiv:2310.01728v2 [cs.LG] https://doi.org/10.48550/arXiv.2310.01728", "10.48550/arXiv.2310.01728"),
    ("doi:10.1016/j.x.2024.1\narXiv:1706.03762v7 [cs.CL]", "10.1016/j.x.2024.1"),       # a printed DOI first
    ("as in Adam (arXiv preprint arXiv:1412.6980, 2014)", None),                          # a reference, not the stamp
    ("Kingma & Ba, arXiv:1412.6980v9", None),
])
def test_page1_doi_reads_arxivs_stamp_when_no_doi_is_printed(page, doi):
    assert page1_doi(page) == doi


def test_a_control_character_ends_a_doi():
    """BMJ's PRISMA 2020 PDF prints its DOI followed by a backspace (U+0008): stored with
    it, the DOI never equalled the 47 citations of 10.1136/bmj.n71 (2026-12-22)."""
    assert page1_doi("Page MJ et al. BMJ 2021;372:n71 doi:10.1136/bmj.n71\x08 Accepted") == "10.1136/bmj.n71"
    assert page1_doi("https://doi.org/10.1016/j.x.2024.1\u200e\nIntro") == "10.1016/j.x.2024.1"   # a direction mark
