import hashlib
import os

import pymupdf
import pytest

from studyapp.corpus.chunk import Chunk, page_span, page_starts
from studyapp.ingest.pdf import PAGE_SEP, ingest_pdfs

DOI = "10.1016/j.jpowsour.2024.234567"


def _make_pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        # One short line per 10 words, small font, so every word lands on the page.
        words = text.split()
        lines = [" ".join(words[i:i + 10]) for i in range(0, len(words), 10)]
        page.insert_text((36, 36), "\n".join(lines), fontsize=4)
    data = doc.tobytes()
    doc.close()
    return data


def _words(prefix: str, n: int) -> str:
    return " ".join(f"{prefix}{i}" for i in range(n))


def _put(folder, data: bytes, name: str | None = None):
    folder.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(data).hexdigest()
    path = folder / (name or f"{sha}.pdf")
    path.write_bytes(data)
    return sha, path


@pytest.fixture
def article(source_paths):
    # 3 pages x 700 words; DOI on page 1.
    data = _make_pdf([f"doi:{DOI} " + _words("alpha", 700), _words("beta", 700), _words("gamma", 700)])
    sha, path = _put(source_paths.articles_dir, data)
    return sha, path


def _ingest(v4, paths, **kw):
    return ingest_pdfs(v4, paths, [paths.articles_dir], "articles", jobs=1, **kw)


def test_page_span_helpers():
    starts = page_starts(["aaaa", "bb", "cccccc"], sep_len=1)   # "aaaa\fbb\fcccccc"
    assert starts == [0, 5, 8]
    assert page_span(Chunk(0, 0, 4, 1), starts) == (1, 1)
    assert page_span(Chunk(0, 2, 7, 2), starts) == (1, 2)
    assert page_span(Chunk(0, 5, 14, 2), starts) == (2, 3)


def test_pages_text_and_chunk_spans(v4, source_paths, article):
    sha, _ = article
    r = _ingest(v4, source_paths)
    assert (r.seen, r.extracted, r.failed, r.hash_mismatch) == (1, 1, [], [])

    kind, doi, page_count, source, path = v4.execute(
        "SELECT kind, doi, page_count, text_source, source_path FROM documents WHERE doc_id = ?", (sha,)
    ).fetchone()
    assert (kind, doi, page_count, source) == ("article", DOI, 3, "pdf")
    assert path == f"articles/{sha}.pdf"

    pages = [t for (t,) in v4.execute("SELECT text FROM pages WHERE doc_id = ? ORDER BY page_no", (sha,))]
    assert len(pages) == 3 and "beta0" in pages[1]
    text = v4.execute("SELECT text FROM doc_text WHERE doc_id = ?", (sha,)).fetchone()[0]
    assert text == PAGE_SEP.join(pages)

    chunks = v4.execute(
        "SELECT char_start, char_end, page_start, page_end FROM chunks WHERE doc_id = ? ORDER BY seq", (sha,)
    ).fetchall()
    assert [(ps, pe) for *_, ps, pe in chunks] == [(1, 2), (2, 3)]   # 2,101 words -> 1000 + 1101
    first_words = [text[s:e].split()[0] for s, e, *_ in chunks]
    assert first_words[0].startswith("doi:")


def test_title_comes_from_name_map(v4, source_paths, article):
    sha, _ = article
    from studyapp.ingest.names import import_article_names
    names = source_paths.root / "article_hashes.json"
    names.write_text(f'{{"{sha}": "Some-Article_2024_JPS.pdf"}}', encoding="utf-8")
    assert import_article_names(v4, names) == 1 and import_article_names(v4, names) == 0
    _ingest(v4, source_paths)
    assert v4.execute("SELECT title FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0] == "Some-Article_2024_JPS"
    # The name map lives in V4's database, independent of V3's JSON.
    assert v4.execute("SELECT count(*) FROM file_names WHERE doc_id = ?", (sha,)).fetchone()[0] == 1


def test_unchanged_files_are_skipped_and_changed_ones_redone(v4, source_paths, article):
    sha, path = article
    _ingest(v4, source_paths)
    r = _ingest(v4, source_paths)
    assert (r.extracted, r.unchanged) == (0, 1)

    # Same name, new bytes (e.g. compressed in place): re-extracted, id kept,
    # and the stale name reported.
    path.write_bytes(_make_pdf([_words("delta", 300)]))
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
    r = _ingest(v4, source_paths)
    assert (r.extracted, r.hash_mismatch) == (1, [sha])
    assert v4.execute("SELECT page_count FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0] == 1
    assert v4.execute("SELECT count(*) FROM pages WHERE doc_id = ?", (sha,)).fetchone()[0] == 1

    assert _ingest(v4, source_paths, force=True).extracted == 1


def test_a_short_paper_in_the_books_folder_is_an_article(v4, source_paths):
    paper, _ = _put(source_paths.books_dir, _make_pdf([f"doi:{DOI} " + _words("alpha", 300)]))
    booklet, _ = _put(source_paths.books_dir, _make_pdf(["Survival Guide " + _words("beta", 300)]))
    brief, _ = _put(source_paths.books_dir, _make_pdf(["doi:10.1007/978-3-319-12345-6 " + _words("gamma", 300)]))
    long, _ = _put(source_paths.books_dir, _make_pdf([f"doi:{DOI}9 " + _words("delta", 60)] + ["x"] * 100))
    run = lambda **kw: ingest_pdfs(v4, source_paths, [source_paths.books_dir], "books", jobs=1, **kw)  # noqa: E731
    kinds = lambda: dict(v4.execute("SELECT doc_id, kind FROM documents"))  # noqa: E731
    want = {paper: "article", booklet: "book", brief: "book", long: "book"}
    assert run().papers_in_books == 1 and kinds() == want
    v4.execute("UPDATE documents SET kind = 'book'")              # filed before this rule existed
    r = run()
    assert (r.extracted, r.papers_in_books) == (0, 1) and kinds() == want
    from studyapp.corpus.doi_match import set_owner_doi
    set_owner_doi(v4, paper, "none")
    run(force=True)
    assert kinds() == want                                        # `meta --doi none` doesn't flip the kind


def test_broken_and_unnamed_pdfs_are_reported_not_fatal(v4, source_paths, article):
    _put(source_paths.articles_dir, b"%PDF-1.7 this is not really a pdf", name="f" * 64 + ".pdf")
    _put(source_paths.articles_dir, _make_pdf(["x"]), name="Downloaded Name.pdf")
    r = _ingest(v4, source_paths)
    assert r.extracted == 1
    assert [doc_id for doc_id, _ in r.failed] == ["f" * 64]
    assert r.not_hash_named == ["Downloaded Name.pdf"]
    assert v4.execute("SELECT count(*) FROM documents WHERE doc_id = ?", ("f" * 64,)).fetchone()[0] == 0


def test_scanned_pdf_is_empty_with_pages_but_no_chunks(v4, source_paths):
    sha, _ = _put(source_paths.articles_dir, _make_pdf(["1", "2", "iii"]))
    _ingest(v4, source_paths)
    status, pages = v4.execute("SELECT text_status, page_count FROM documents WHERE doc_id = ?", (sha,)).fetchone()
    assert (status, pages) == ("empty", 3)
    assert v4.execute("SELECT count(*) FROM chunks WHERE doc_id = ?", (sha,)).fetchone()[0] == 0


def test_pdf_text_replaces_page_less_fallback_text(v4, source_paths, article):
    sha, _ = article
    # One of the 44 books whose text came from V2 (no pages), until its PDF turns up.
    v4.execute("INSERT INTO documents(doc_id, kind, text_status, text_source, ingested_at) "
               "VALUES (?, 'book', 'ok', 'v2', 'then')", (sha,))
    v4.execute("INSERT INTO doc_text VALUES (?, 'x', ?)", (sha, "page-less text " * 100))
    v4.commit()
    _ingest(v4, source_paths)
    assert v4.execute("SELECT text_source FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0] == "pdf"
    assert v4.execute("SELECT count(*) FROM pages WHERE doc_id = ?", (sha,)).fetchone()[0] == 3


def test_parallel_extraction_matches_serial(v4, source_paths, article):
    _put(source_paths.articles_dir, _make_pdf([_words("omega", 50)]))
    r = ingest_pdfs(v4, source_paths, [source_paths.articles_dir], "articles", jobs=2, batch=1)
    assert r.extracted == 2 and not r.failed


# --- Books --------------------------------------------------------------------

def _ingest_books(v4, paths, archive, **kw):
    return ingest_pdfs(v4, paths, [paths.books_dir, archive], "books", jobs=1, **kw)


def test_books_from_archive_are_books_with_logical_path(v4, source_paths, tmp_path):
    archive = tmp_path / "D_drive"
    # A book's own DOI on page 1 must not turn it into an article.
    sha, _ = _put(archive, _make_pdf(["doi:10.1007/978-3-319-12345-6 " + _words("chapter", 300), _words("more", 300)]))
    r = _ingest_books(v4, source_paths, archive)
    assert (r.extracted, r.failed, r.hash_mismatch) == (1, [], [])
    kind, path, pages = v4.execute(
        "SELECT kind, source_path, page_count FROM documents WHERE doc_id = ?", (sha,)).fetchone()
    assert (kind, path, pages) == ("book", f"books/{sha}.pdf", 2)


def test_books_are_not_hashed(v4, source_paths, tmp_path):
    archive = tmp_path / "D_drive"
    _put(archive, _make_pdf([_words("compressed", 100)]), name="a" * 64 + ".pdf")  # name != bytes
    r = _ingest_books(v4, source_paths, archive)
    assert r.extracted == 1 and r.hash_mismatch == []


def test_same_file_in_both_libraries_is_extracted_once(v4, source_paths, article, tmp_path):
    sha, path = article
    archive = tmp_path / "D_drive"
    _put(archive, path.read_bytes())
    _ingest(v4, source_paths)
    r = _ingest_books(v4, source_paths, archive)
    assert (r.extracted, r.in_other_corpus) == (0, 1)
    assert v4.execute("SELECT kind FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0] == "article"


def test_small_batches_commit_as_they_go(v4, source_paths, tmp_path):
    archive = tmp_path / "D_drive"
    for i in range(5):
        _put(archive, _make_pdf([_words(f"book{i}x", 60)]))
    commits = []
    r = _ingest_books(v4, source_paths, archive, batch=2, progress=lambda d, t: commits.append(d))
    assert r.extracted == 5
    assert commits == [2, 4, 5]


def test_titles_refresh_when_names_or_cleanup_change(v4, source_paths, article):
    sha, _ = article
    _ingest(v4, source_paths)
    assert v4.execute("SELECT title FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0] is None
    v4.execute("INSERT INTO file_names VALUES (?, 'articles', 0, 'Late Name_26_11_22_12_19_06 (1).pdf')", (sha,))
    v4.commit()
    r = _ingest(v4, source_paths)                    # unchanged file: not re-extracted ...
    assert r.extracted == 0
    assert v4.execute("SELECT title FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0] == "Late Name"  # ... but retitled


def _fake_extract(path, **_):
    """Worker for the test below (top level: the pool's processes import it).
    'crash*' dies the way a MuPDF segfault does; 'hang*' never returns."""
    import time
    from studyapp.ingest.pdf import Extracted
    if path.stem.startswith("crash"):
        os._exit(3)
    if path.stem.startswith("hang"):
        time.sleep(120)
    return Extracted(path.stem, path, 0, 0, None, pages=[path.stem])


def test_a_pdf_that_crashes_or_hangs_its_worker_fails_alone(tmp_path):
    """Before, a crash stopped the stage (BrokenProcessPool) and a hang stalled
    it forever; failures aren't stored, so every rerun hit the same file."""
    import time
    from studyapp.ingest.pdf import _extract_all
    names = ["a", "b", "crash1", "c", "d", "e", "hang1", "f", "g"]
    files = []
    for n in names:
        (tmp_path / f"{n}.pdf").write_bytes(b"%PDF-1.4")
        files.append(tmp_path / f"{n}.pdf")
    t0 = time.monotonic()
    out = list(_extract_all(files, jobs=2, window=3, verify_hash=False, work=_fake_extract, timeout=4))
    assert [r.path.stem for r in out] == names                              # input order kept
    assert {r.path.stem: r.error for r in out if r.error} == {
        "crash1": "the extractor crashed on this file (its worker process died)",
        "hang1": "extraction timed out after 4 s"}
    assert all(r.pages == [r.path.stem] for r in out if not r.error)       # the others all extracted
    assert time.monotonic() - t0 < 110      # the hung worker was killed (it sleeps 120 s); each pool's start-up isn't timed


class _DiesWhenUnpickled:
    """A work function that kills any worker that unpickles it: a worker that
    can't start (a crash importing fitz, a paging file too small)."""
    def __reduce__(self):
        return (os._exit, (3,))


def test_a_worker_that_dies_starting_fails_each_file_not_the_run(tmp_path):
    """The pool warm-up (which keeps start-up out of the timeout) must not turn a
    dying worker into an exception for the whole stage (review, 2026-12-13)."""
    from studyapp.ingest.pdf import _extract_all
    files = []
    for n in ["a", "b"]:
        (tmp_path / f"{n}.pdf").write_bytes(b"%PDF-1.4")
        files.append(tmp_path / f"{n}.pdf")
    out = list(_extract_all(files, jobs=2, window=2, verify_hash=False, work=_DiesWhenUnpickled(), timeout=20))
    assert [r.path.stem for r in out] == ["a", "b"]
    assert {r.error for r in out} == {"the extractor crashed on this file (its worker process died)"}


def test_a_file_moved_to_a_drive_with_2_second_timestamps_is_unchanged(v4, source_paths, article):
    """exFAT rounds the modification time: books moved to the archive were extracted again (2026-12-24)."""
    _, path = article
    _ingest(v4, source_paths)
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_999_999_900))
    assert _ingest(v4, source_paths).unchanged == 1
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 3 * 10**9))
    assert _ingest(v4, source_paths).extracted == 1
