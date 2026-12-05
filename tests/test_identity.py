import pytest

from studyapp.ingest.identity import clean_doi, clean_title, find_article_doi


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
