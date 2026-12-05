import pytest
from test_pdf import _make_pdf, _put, _words

from studyapp.corpus import vectors
from studyapp.corpus.vectors import build_index, update_terms
from studyapp.ingest.pdf import ingest_pdfs
from studyapp.use.passages import best_passage
from studyapp.use.query import load_index, prompt_vector, rank

MATCH = "Liquid water flooding in the cathode membrane reduces the stack voltage."


@pytest.fixture
def indexed(v4, source_paths, tmp_path, monkeypatch):
    """A 3-page book whose middle page (= its middle chunk) is about flooding."""
    monkeypatch.setattr(vectors, "VOCAB_MIN_DF", 1)
    pages = [_words("alpha", 1000), _words("beta", 600) + " " + MATCH + " " + _words("beta", 400),
             _words("gamma", 1000)]
    sha, _ = _put(source_paths.books_dir, _make_pdf(pages))
    ingest_pdfs(v4, source_paths, [source_paths.books_dir], "books", jobs=1)
    update_terms(v4, jobs=1)
    build_index(v4, tmp_path / "vectors")
    return sha, load_index(tmp_path / "vectors")


def test_best_passage_finds_page_and_snippet(v4, indexed):
    sha, index = indexed
    assert v4.execute("SELECT count(*) FROM chunks WHERE doc_id = ?", (sha,)).fetchone()[0] == 3
    q, _, _ = prompt_vector(index, "membrane flooding")
    p = best_passage(v4, index, q, sha)
    assert (p.page, p.page_start, p.chunk_seq) == (2, 2, 1)
    assert "flooding in the cathode membrane" in p.snippet
    assert len(p.snippet) <= 250 and p.snippet.startswith("…")   # windowed: a long run-on


def test_rank_attaches_passages_to_top_hits_only(v4, indexed):
    sha, index = indexed
    hit = rank(index, v4, "membrane flooding").hits[0]
    assert hit.doc_id == sha and hit.passage.page == 2
    assert rank(index, v4, "membrane flooding", passages=0).hits[0].passage is None


def test_reference_lists_are_recognised():
    from studyapp.use.passages import is_reference_text

    refs = " ".join(f"[{i}] A. Author, B. Author, et al., Water flooding in fuel cells, J. Power Sources "
                    f"45 (3), 2019; pp. 12-19. doi:10.1016/j.x.{i}" for i in range(30))
    body = ("Liquid water flooding in the cathode reduces the voltage of the stack, as shown in [12]. "
            "We therefore propose a new flow field and validate it experimentally on a 5 kW stack. ") * 20
    assert is_reference_text(refs) and not is_reference_text(body)
