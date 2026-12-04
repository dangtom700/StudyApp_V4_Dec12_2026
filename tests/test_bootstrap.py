from conftest import ARTICLE_TEXT, SHA_ARTICLE, SHA_BOOK, SHA_BOTH, SHA_EMPTY, SHA_V3_BOOK

from studyapp.corpus.stats import corpus_counts
from studyapp.ingest.bootstrap import bootstrap

TABLES = ["documents", "doc_sources", "doc_text", "chunks", "build_state"]


def _dump(conn):
    return {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall()) for t in TABLES}


def _doc(conn, sha):
    row = conn.execute(
        "SELECT kind, title, doi, page_count, source_path, text_status FROM documents WHERE doc_id = ?", (sha,)
    ).fetchone()
    return dict(zip(["kind", "title", "doi", "page_count", "source_path", "text_status"], row))


def test_bootstrap_is_idempotent(v4, source_paths):
    first = bootstrap(v4, source_paths)
    assert first.inserted == 5 and not first.warnings
    before = _dump(v4)

    # Unchanged inputs: the whole stage is skipped.
    assert bootstrap(v4, source_paths).skipped_stage
    # Forced: every document is rechecked and still nothing changes.
    forced = bootstrap(v4, source_paths, force=True)
    assert (forced.inserted, forced.updated, forced.rechunked, forced.unchanged) == (0, 0, 0, 5)
    assert _dump(v4) == before


def test_duplicate_across_corpora_collapses_to_one_row(v4, source_paths):
    bootstrap(v4, source_paths)
    assert v4.execute("SELECT count(*) FROM documents WHERE doc_id = ?", (SHA_BOTH,)).fetchone()[0] == 1
    corpora = v4.execute("SELECT corpus FROM doc_sources WHERE doc_id = ? ORDER BY corpus", (SHA_BOTH,)).fetchall()
    assert corpora == [("v2",), ("v3",)]

    doc = _doc(v4, SHA_BOTH)
    assert doc["kind"] == "article"                       # the DOI wins over being in V2
    assert doc["doi"] == "10.1016/j.ijhydene.2019.07.169"
    assert doc["title"] == "PEMFC-review_2019_IJHE"        # article name map preferred for articles
    assert doc["source_path"] == f"articles/{SHA_BOTH}.pdf"

    counts = corpus_counts(v4)
    assert counts["overlap_v2_v3"] == 1 and counts["documents"] == 5


def test_kinds_titles_and_status(v4, source_paths):
    bootstrap(v4, source_paths)

    book = _doc(v4, SHA_BOOK)
    assert book["kind"] == "book" and book["title"] == "Engineering Thermodynamics"
    assert book["source_path"] == f"books/{SHA_BOOK}.pdf" and book["page_count"] is None

    assert _doc(v4, SHA_ARTICLE)["kind"] == "article"
    v3_book = _doc(v4, SHA_V3_BOOK)
    assert v3_book["kind"] == "book" and v3_book["doi"] is None   # 837 pages, no DOI

    empty = _doc(v4, SHA_EMPTY)
    assert empty["text_status"] == "empty"
    assert v4.execute("SELECT count(*) FROM chunks WHERE doc_id = ?", (SHA_EMPTY,)).fetchone()[0] == 0


def test_chunk_offsets_point_into_doc_text(v4, source_paths):
    bootstrap(v4, source_paths)
    text = v4.execute("SELECT text FROM doc_text WHERE doc_id = ?", (SHA_BOOK,)).fetchone()[0]
    chunks = v4.execute(
        "SELECT char_start, char_end, n_tokens FROM chunks WHERE doc_id = ? ORDER BY seq", (SHA_BOOK,)
    ).fetchall()
    assert [n for *_, n in chunks] == [1000, 1000, 600]        # 600-word tail is above the merge threshold
    assert sum(len(text[s:e].split()) for s, e, _ in chunks) == len(text.split())


def test_changed_text_is_rechunked(v4, source_paths):
    bootstrap(v4, source_paths)
    (source_paths.v2_raw_text / f"{SHA_BOOK}.txt").write_text(ARTICLE_TEXT, encoding="utf-8")
    result = bootstrap(v4, source_paths)
    assert not result.skipped_stage and result.rechunked == 1 and result.updated == 1
    assert v4.execute("SELECT count(*) FROM chunks WHERE doc_id = ?", (SHA_BOOK,)).fetchone()[0] == 1
