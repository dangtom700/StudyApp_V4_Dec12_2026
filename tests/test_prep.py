import dataclasses
import hashlib

import pymupdf
import pytest
from test_pdf import DOI, _make_pdf, _put, _words

from studyapp.ingest.pdf import ingest_pdfs
from studyapp.prep import compress as compress_mod
from studyapp.prep.common import record_name
from studyapp.prep.dedupe import dedupe
from studyapp.prep.hashing import hash_incoming

TEXT_B = [_words("thermo", 700), _words("entropy", 700), _words("enthalpy", 700)]


def _make_pdf_variant(pages, title):
    """Same text, different bytes (as a re-encoded copy would be)."""
    doc = pymupdf.open(stream=_make_pdf(pages), filetype="pdf")
    doc.set_metadata({"title": title})
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def library(v4, source_paths):
    """Two ingested articles: A (with a DOI) and B."""
    folder = source_paths.articles_dir
    sha_a, path_a = _put(folder, _make_pdf([f"doi:{DOI} " + _words("alpha", 700)]))
    sha_b, _ = _put(folder, _make_pdf(TEXT_B))
    ingest_pdfs(v4, source_paths, [folder], "articles", jobs=1)
    return {"a": sha_a, "b": sha_b, "path_a": path_a, "folder": folder}


def _decisions(result):
    return {d.name: (d.tier, d.keeper) for d in result.duplicates}


def test_dedupe_tiers(v4, source_paths, library):
    folder, a, b = library["folder"], library["a"], library["b"]
    (folder / "exact copy.pdf").write_bytes(library["path_a"].read_bytes())
    record_name(v4, b, "articles", "B as downloaded.pdf")
    (folder / "B as downloaded.pdf").write_bytes(_make_pdf([_words("whatever", 400)]))
    (folder / "same doi.pdf").write_bytes(_make_pdf([f"doi:{DOI} " + _words("preproof", 500)]))
    (folder / "recompressed B.pdf").write_bytes(_make_pdf_variant(TEXT_B, "re-encoded"))
    edited = [TEXT_B[0].replace("thermo5 ", "thermoX "), TEXT_B[1], TEXT_B[2]]
    (folder / "near B.pdf").write_bytes(_make_pdf_variant(edited, "edited"))
    (folder / "new paper.pdf").write_bytes(_make_pdf([_words("novel", 600)]))
    # A's download name cut short, but another paper (another DOI): not a duplicate.
    record_name(v4, a, "articles", "A-cut-name_2026.pdf")
    (folder / "A-cut-name_2026.pdf").write_bytes(_make_pdf(["doi:10.1016/j.other.2026.000001 " + _words("other", 500)]))

    r = dedupe(v4, folder, "articles")
    assert _decisions(r) == {
        "exact copy.pdf": ("sha256", a),
        "B as downloaded.pdf": ("filename", b),
        "same doi.pdf": ("doi", a),
        "recompressed B.pdf": ("text-hash", b),
        "near B.pdf": ("text-fuzzy", b),
    }
    assert [d.name for d in r.unique] == ["A-cut-name_2026.pdf", "new paper.pdf"]
    assert {d.action for d in r.duplicates} == {"deleted"}
    assert not any((folder / name).exists() for name in _decisions(r))      # deleted, not moved
    assert not (folder / "_duplicates").exists()
    assert (folder / "new paper.pdf").exists() and (folder / "A-cut-name_2026.pdf").exists()
    # The duplicate's download name now points at the copy kept.
    assert v4.execute("SELECT count(*) FROM file_names WHERE doc_id = ? AND name = 'same doi.pdf'", (a,)).fetchone()[0] == 1
    assert v4.execute("SELECT count(*) FROM dedupe_log").fetchone()[0] == 5


def test_dedupe_twins_and_dry_run(v4, source_paths, library):
    folder = library["folder"]
    data = _make_pdf([_words("brandnew", 500)])
    (folder / "download (1).pdf").write_bytes(data)
    (folder / "download.pdf").write_bytes(data)

    dry = dedupe(v4, folder, "articles", dry_run=True)
    assert [(d.tier, d.action) for d in dry.duplicates] == [("incoming-twin", "would-delete")]
    assert (folder / "download (1).pdf").exists() and (folder / "download.pdf").exists()
    assert v4.execute("SELECT count(*) FROM dedupe_log").fetchone()[0] == 0

    r = dedupe(v4, folder, "articles")
    assert [d.name for d in r.unique] == ["download (1).pdf"]      # same size: first by name stays
    assert [d.name for d in r.duplicates] == ["download.pdf"]
    assert (folder / "download (1).pdf").exists() and not (folder / "download.pdf").exists()


def test_hash_renames_records_names_and_rekeys_compression_log(v4, source_paths, library):
    folder = library["folder"]
    data = _make_pdf([_words("fresh", 300)])
    sha = hashlib.sha256(data).hexdigest()
    (folder / "Fresh Paper_2026.pdf").write_bytes(data)
    v4.execute("INSERT INTO compression_log VALUES ('t', 'Fresh Paper_2026.pdf', 'compressed', 9, ?, 'ebook', 1)",
               (len(data),))
    (folder / "copy of A.pdf").write_bytes(library["path_a"].read_bytes())

    r = hash_incoming(v4, source_paths, folder, "articles")
    assert r.renamed == [("Fresh Paper_2026.pdf", sha)]
    assert [name for name, _ in r.duplicates] == ["copy of A.pdf"]
    assert (folder / f"{sha}.pdf").read_bytes() == data
    assert not (folder / "copy of A.pdf").exists() and not (folder / "_duplicates").exists()
    assert v4.execute("SELECT new_name FROM rename_log WHERE old_name = 'copy of A.pdf'").fetchone()[0] == "(deleted)"
    assert v4.execute("SELECT name FROM file_names WHERE doc_id = ?", (sha,)).fetchone()[0] == "Fresh Paper_2026.pdf"
    assert v4.execute("SELECT file FROM compression_log").fetchone()[0] == f"{sha}.pdf"
    assert v4.execute("SELECT count(*) FROM rename_log").fetchone()[0] == 2

    # The new name is then the title at ingest.
    ingest_pdfs(v4, source_paths, [folder], "articles", jobs=1)
    assert v4.execute("SELECT title FROM documents WHERE doc_id = ?", (sha,)).fetchone()[0] == "Fresh Paper_2026"


def test_concept_ids_are_never_reused(v4):
    from studyapp import db
    assert db.new_concept_ids(v4, 2) == [1, 2]
    v4.executemany("INSERT INTO concepts VALUES (?, 'x', 'article', 1, 'active')", [(1,), (2,)])
    v4.execute("DELETE FROM concepts WHERE concept_id = 2")       # the top id goes...
    assert db.new_concept_ids(v4, 1) == [3]                       # ...and is not handed out again
    assert db.new_concept_ids(v4, 0) == []


def test_legacy_compression_logs_import_once(v4, source_paths, tmp_path):
    legacy = tmp_path / "legacy"
    (legacy / "ledgers").mkdir(parents=True)
    (legacy / "ledgers" / "v2_compression_log.csv").write_text(
        "timestamp,file,status,in_bytes,out_bytes,pct_saved,preset,pages\n"
        "2026-11-06T21:00:08,x.pdf,compressed,200,100,50,ebook,\n", encoding="utf-8")
    paths = dataclasses.replace(source_paths, legacy_dir=legacy)
    assert compress_mod.import_legacy_logs(v4, paths) == 1
    assert compress_mod.import_legacy_logs(v4, paths) == 0


def test_compress_selection_skips_logged_files(v4, source_paths, library):
    folder = library["folder"]
    (folder / "incoming.pdf").write_bytes(_make_pdf([_words("big", 50)]))
    todo, skipped = compress_mod.select_files(v4, [folder], library=False, force=False)
    assert [f.name for f in todo] == ["incoming.pdf"]                 # hash-named files untouched
    todo, _ = compress_mod.select_files(v4, [folder], library=True, force=False)
    assert len(todo) == 3
    a = library["path_a"]
    v4.execute("INSERT INTO compression_log VALUES ('t', ?, 'compressed', 1, ?, 'ebook', 1)", (a.name, a.stat().st_size))
    todo, skipped = compress_mod.select_files(v4, [folder], library=True, force=False)
    assert a not in todo and skipped == 1


def test_fingerprints_carry_their_sketch(v4, library):
    from studyapp.prep import fingerprint as fp
    assert fp.update_fingerprints(v4) == 2
    rows = dict(v4.execute("SELECT doc_id, sketch FROM doc_fingerprints"))
    assert all(blob is not None for blob in rows.values())
    assert len(fp.unpack(rows[library["a"]])) == fp.SKETCH_SIZE         # 700 words: enough for a full sketch
    v4.execute("UPDATE doc_fingerprints SET sketch = NULL WHERE doc_id = ?", (library["b"],))   # an older row
    assert fp.update_fingerprints(v4) == 1 and fp.update_fingerprints(v4) == 0
    assert fp.library_sketch(v4, library["b"]) == fp.sketch(fp.canonical(
        v4.execute("SELECT text FROM doc_text WHERE doc_id = ?", (library["b"],)).fetchone()[0]))


def test_compress_never_twice_for_a_hash_named_file(v4, source_paths, library):
    """A hash-named file compressed once is skipped even when its size changed
    since (236 V2 books were compressed again after V2 logged them)."""
    folder, a = library["folder"], library["path_a"]
    (folder / "incoming.pdf").write_bytes(_make_pdf([_words("big", 50)]))
    v4.executemany("INSERT INTO compression_log VALUES ('t', ?, ?, 1, 12345, 'ebook', 1)",
                   [(a.name, "compressed"), (a.name, "kept-original"), ("incoming.pdf", "compressed")])
    todo, skipped = compress_mod.select_files(v4, [folder], library=True, force=False)
    assert a not in todo and skipped == 1
    assert folder / "incoming.pdf" in todo          # a download name can recur: size rule only
    todo, skipped = compress_mod.select_files(v4, [folder], library=True, force=True)
    assert a in todo and skipped == 0


def test_compress_with_real_ghostscript(v4, source_paths, library):
    try:
        gs = compress_mod.find_ghostscript()
    except RuntimeError:
        pytest.skip("Ghostscript not installed")
    folder = library["folder"]
    pdf = folder / "to compress.pdf"
    pdf.write_bytes(_make_pdf([_words("page", 200), _words("more", 200)]))
    row = compress_mod.compress_one(pdf, gs, "ebook")
    assert row["status"] in ("compressed", "kept-original")
    with pymupdf.open(pdf) as doc:
        assert doc.page_count == 2                                    # still a valid 2-page PDF
    assert not list(folder.glob("*.gstmp"))
    r = compress_mod.compress(v4, source_paths, [folder], jobs=1)      # logs it
    r2 = compress_mod.compress(v4, source_paths, [folder], jobs=1)
    assert r2.todo == [] and r2.skipped >= 1                          # never twice


def test_sweep_reports_library_duplicates(v4, source_paths, library):
    from studyapp.prep.dedupe import sweep

    folder = library["folder"]
    sha_copy, _ = _put(folder, _make_pdf_variant(TEXT_B, "second copy"))          # same text as B
    sha_doi, _ = _put(folder, _make_pdf([f"doi:{DOI} " + _words("preproof", 500)]))  # same DOI as A
    ingest_pdfs(v4, source_paths, [folder], "articles", jobs=1)
    groups = {g.tier: g for g in sweep(v4)}
    assert set(groups) == {"text-hash", "doi"}
    assert sorted([groups["text-hash"].keeper, *groups["text-hash"].others]) == sorted([library["b"], sha_copy])
    assert sorted([groups["doi"].keeper, *groups["doi"].others]) == sorted([library["a"], sha_doi])
    assert v4.execute("SELECT count(*) FROM documents").fetchone()[0] == 4      # nothing removed


def test_dedupe_ignores_doi_case(v4, source_paths, library):
    """Kluwer prints 10.1023/A:..., a learned DOI is lowercase: the same paper."""
    folder = library["folder"]
    (folder / "shouty doi.pdf").write_bytes(_make_pdf([f"doi:{DOI.upper()} " + _words("loud", 500)]))
    assert _decisions(dedupe(v4, folder, "articles")) == {"shouty doi.pdf": ("doi", library["a"])}


def test_sweep_groups_dois_differing_in_case(v4, source_paths, library):
    from studyapp.prep.dedupe import sweep

    sha, _ = _put(library["folder"], _make_pdf([f"doi:{DOI.upper()} " + _words("loud", 500)]))
    ingest_pdfs(v4, source_paths, [library["folder"]], "articles", jobs=1)
    groups = {g.tier: g for g in sweep(v4)}
    assert sorted([groups["doi"].keeper, *groups["doi"].others]) == sorted([library["a"], sha])


def test_dedupe_never_deletes_a_paper_as_a_copy_of_its_corrigendum(v4, source_paths, library):
    """2026-12-19: a paper was deleted because its corrigendum, held, carried its DOI."""
    folder, a = library["folder"], library["a"]
    v4.execute("UPDATE documents SET title = 'Corrigendum to \u201cAlpha\u201d' WHERE doc_id = ?", (a,))
    record_name(v4, a, "articles", "Alpha-study_2026_Energy.pdf")       # the deleted copy's name, recorded then
    v4.commit()
    (folder / "Alpha-study_2026_Energy.pdf").write_bytes(_make_pdf([f"doi:{DOI} " + _words("paper", 500)]))
    (folder / "Corrigendum-to--Alpha_2026_Energy.pdf").write_bytes(_make_pdf([f"doi:{DOI} " + _words("again", 500)]))
    r = dedupe(v4, folder, "articles")
    assert _decisions(r) == {"Corrigendum-to--Alpha_2026_Energy.pdf": ("doi", a)}
    assert (folder / "Alpha-study_2026_Energy.pdf").exists()


def test_dedupe_finds_the_paper_when_a_notice_shares_its_doi(v4, source_paths, library):
    folder, a, b = library["folder"], library["a"], library["b"]
    first, second = sorted((a, b))
    v4.execute("UPDATE documents SET doi = ?", (DOI,))
    v4.execute("UPDATE documents SET title = 'Erratum to X' WHERE doc_id = ?", (first,))
    v4.commit()
    (folder / "X again.pdf").write_bytes(_make_pdf([f"doi:{DOI} " + _words("paper", 500)]))
    assert _decisions(dedupe(v4, folder, "articles")) == {"X again.pdf": ("doi", second)}


# --- re-downloads of files stored compressed ------------------------------------------

def _log_original(conn, doc_id, data, pages=1):
    """As if the library document `doc_id` had been compressed from `data`."""
    conn.execute("INSERT INTO compression_log VALUES ('t', ?, 'compressed', ?, 1, 'ebook', ?)",
                 (f"{doc_id}.pdf", len(data), pages))
    conn.commit()


def test_dedupe_knows_the_original_bytes_of_a_compressed_document(v4, source_paths, library, monkeypatch):
    """compress records the original's hash, hash re-keys it, dedupe matches it: whatever its text or name."""
    folder = library["folder"]
    original = _make_pdf([_words("scan", 900)])
    (folder / "Fresh.pdf").write_bytes(original)

    def fake_gs(cmd, **kw):
        out = cmd[cmd.index("-o") + 1]
        with open(out, "wb") as f:
            f.write(_make_pdf([_words("x", 300)]))
        return type("Proc", (), {"returncode": 0})()

    monkeypatch.setattr(compress_mod, "find_ghostscript", lambda: "gs")
    monkeypatch.setattr(compress_mod.subprocess, "run", fake_gs)
    r = compress_mod.compress(v4, source_paths, [folder], jobs=1)
    assert [row["status"] for row in r.rows] == ["compressed"]
    (_, sha), = hash_incoming(v4, source_paths, folder, "articles").renamed
    ingest_pdfs(v4, source_paths, [folder], "articles", jobs=1)

    (folder / "Another name.pdf").write_bytes(original)
    assert _decisions(dedupe(v4, folder, "articles")) == {"Another name.pdf": ("original", sha)}


def test_a_stale_original_hash_is_not_passed_on_to_another_file_of_that_name(v4, source_paths, library, monkeypatch):
    folder = library["folder"]
    v4.execute("INSERT INTO original_files VALUES ('dead', 'Fresh.pdf')")       # compressed, never hashed, then removed
    (folder / "Fresh.pdf").write_bytes(_make_pdf([_words("other", 300)]))
    monkeypatch.setattr(compress_mod, "find_ghostscript", lambda: "gs")
    monkeypatch.setattr(compress_mod.subprocess, "run", lambda *a, **kw: type("Proc", (), {"returncode": 1})())
    compress_mod.compress(v4, source_paths, [folder], jobs=1)
    hash_incoming(v4, source_paths, folder, "articles")
    assert v4.execute("SELECT count(*) FROM original_files").fetchone()[0] == 0


def test_dedupe_matches_an_original_by_size_pages_and_name(v4, source_paths, library):
    """2026-12-25: four books came in twice; their originals' hashes were never kept, their sizes were."""
    folder, b = library["folder"], library["b"]
    record_name(v4, b, "books", "Thoughts in Physics_26_12_24_15_19_15.pdf")
    again = _make_pdf([_words("unlike", 500)])
    _log_original(v4, b, again)
    (folder / "Thoughts in Physics_26_12_25_10_25_16 (1).pdf").write_bytes(again)
    assert _decisions(dedupe(v4, folder, "articles")) == {
        "Thoughts in Physics_26_12_25_10_25_16 (1).pdf": ("original-size", b)}


def test_size_and_pages_alone_never_delete(v4, source_paths, library):
    """2 of 20 library pairs of one size and page count were different papers."""
    folder, b = library["folder"], library["b"]
    record_name(v4, b, "books", "Thoughts in Physics.pdf")
    other = _make_pdf([_words("unlike", 500)])
    _log_original(v4, b, other)
    (folder / "Another paper.pdf").write_bytes(other)
    assert dedupe(v4, folder, "articles").duplicates == []
    v4.execute("UPDATE compression_log SET pages = 7")              # the name agrees, the page count doesn't
    (folder / "Thoughts in Physics_26_12_25_10_25_16.pdf").write_bytes(other)
    assert {d.tier for d in dedupe(v4, folder, "articles").duplicates} <= {"incoming-twin"}
