import hashlib

from studyapp.corpus.citations import (cited_by, cited_by_counts, cites, dewrap, enrich_citations,
                                       extract_citations, is_stub, missing)


def test_dewrap_joins_wrapped_dois_only():
    assert dewrap("https://doi.org/10.1016/j.\nijhydene.2021.03.117.") == \
        "https://doi.org/10.1016/j.ijhydene.2021.03.117."
    assert dewrap("doi:10.1109/TIM.\n2019.2962850") == "doi:10.1109/TIM.2019.2962850"
    assert dewrap("10.1007/s00603-016-\n1113-y") == "10.1007/s00603-016-1113-y"
    assert dewrap("10.1061/(ASCE)\nGT.1943-5606.0002") == "10.1061/(ASCE)GT.1943-5606.0002"
    # A complete DOI, then the next reference's author: not a wrap.
    kept = "10.1016/j.oceaneng.2023.114274.\nHuang, X., 2024."
    assert dewrap(kept) == kept
    kept = "10.1016/j.energy.2020.118830.\nhttps://doi.org/10.1016/j.x.2021.1"
    assert dewrap(kept) == kept


def test_stubs():
    assert all(is_stub(d) for d in ("10.1016/j", "10.1061/(asce", "10.1061/(asce)", "10.1023/a:", "10.1/ab"))
    assert not any(is_stub(d) for d in ("10.1016/s0013-4686(24)00377-3", "10.1109/4235.996017"))


REFS = (
    "Our own paper https://doi.org/10.1016/j.own.2026.1 funded by doi:10.13039/501100001809.\n"
    "References\n"
    "[1] K. Deb, A. Pratap, A fast and elitist multiobjective genetic algorithm: NSGA-II, IEEE Trans. "
    "Evol. Comput. 6 (2002) 182-197. https://doi.org/10.1109/4235.996017.\n"
    "[2] M. Raissi, Physics-informed neural networks, J. Comput. Phys. 378 (2019) 686-707. "
    "https://doi.org/10.1016/j.\njcp.2018.10.045.\n"
    "[3] Broken stub https://doi.org/10.1016/j.\n[4] Deb again https://doi.org/10.1109/4235.996017\n"
)


def test_extract_citations_labels_and_filters():
    found = extract_citations(REFS, own_doi="10.1016/J.OWN.2026.1")
    assert [c.doi for c in found] == ["10.1109/4235.996017", "10.1016/j.jcp.2018.10.045"]
    assert found[0].ref_text.startswith("K. Deb, A. Pratap, A fast and elitist")
    assert found[0].ref_text.endswith("182-197")
    assert found[1].ref_text.startswith("M. Raissi, Physics-informed")


def _doc(conn, doc_id, text, doi=None, kind="article", title=None):
    sha = hashlib.sha256(text.encode()).hexdigest()
    conn.execute("INSERT INTO documents(doc_id, kind, title, doi, text_status, text_source, ingested_at) "
                 "VALUES (?,?,?,?, 'ok', 'pdf', 'now') ON CONFLICT(doc_id) DO NOTHING",
                 (doc_id, kind, title or doc_id[:4], doi))
    conn.execute("INSERT INTO doc_text VALUES (?,?,?) ON CONFLICT(doc_id) DO UPDATE SET "
                 "text_sha256 = excluded.text_sha256, text = excluded.text", (doc_id, sha, text))
    conn.commit()


A, B, C = "a" * 64, "b" * 64, "c" * 64
DOI_A, DOI_X = "10.1016/j.jpowsour.2020.228000", "10.1038/s41586-021-03482-7"


def test_graph_missing_and_incremental(v4):
    _doc(v4, A, "a paper about fuel cells", doi=DOI_A.upper())          # DOIs match case-insensitively
    _doc(v4, B, f"[1] A. One, Fuel cells. doi:{DOI_A}\n[2] K. Jiao, Designing PEMFCs, Nature. doi:{DOI_X}")
    _doc(v4, C, f"[1] Jiao K et al. Designing the next generation of PEM fuel cells. https://doi.org/{DOI_X}",
         kind="book")
    r = enrich_citations(v4)
    assert (r.parsed, r.citations) == (3, 3)
    assert [d.doc_id for d in cites(v4, B)] == [A]
    assert [d.doc_id for d in cited_by(v4, A)] == [B]
    assert cited_by_counts(v4, [A, B]) == {A: 1, B: 0}
    m = missing(v4, min_citers=2)
    assert [(x.doi, x.citers) for x in m] == [(DOI_X, 2)]
    assert "Jiao" in m[0].label

    assert enrich_citations(v4).parsed == 0                              # unchanged
    _doc(v4, C, "no references any more", kind="book")
    assert enrich_citations(v4).parsed == 1
    assert missing(v4, min_citers=2) == []

    # A paper added later links up without re-parsing anything.
    _doc(v4, "d" * 64, "the Nature paper itself", doi=DOI_X)
    assert [d.doc_id for d in cited_by(v4, "d" * 64)] == [B]


ZWSP = chr(0x200B)    # zero-width space


def test_zero_width_spaces_inside_dois():
    found = extract_citations("[1] Jumper J. Nature 596 (2021). https://doi.org/10.1038/" + ZWSP + "s41" + ZWSP + "586-021-03819-2\n")
    assert [c.doi for c in found] == ["10.1038/s41586-021-03819-2"]


def test_book_typesetting_hyphens_and_digitless_stubs():
    hy = chr(0x2010)
    nl = chr(10)
    text = (f"[1] A. B, Heliyon 7 (2021). https://doi.org/10.1016/j.heli{hy}{nl}yon.2021.e06543{nl}"
            f"[2] C. D, Springer. https://doi.org/10.1007/978{hy}1{hy}4939{hy}{nl}2113{hy}3{nl}"
            f"[3] E. F, PLoS One. https://doi.org/10.1371/journal{nl}")
    assert [c.doi for c in extract_citations(text)] == ["10.1016/j.heliyon.2021.e06543", "10.1007/978-1-4939-2113-3"]
    assert is_stub("10.1371/journal.pone") and is_stub("10.1016/j.jclepro")


def test_soft_hyphen_line_breaks_inside_dois():
    # Real reference lists: a soft hyphen (U+00AD) where the DOI's own "-" was broken across lines.
    sh, nl = "\xad", chr(10)
    text = (f"[54] Res. Prospects, 767–791. https://doi.org/10.1007/978{sh}{nl}3-030-85603-8_23. {nl}"
            f"[55] Sci. Rep. 7 (2017) 8837. https://doi.org/10.1038/s41598{sh}{nl}017-08879-x. {nl}"
            f"[56] After a letter it is only a break: https://doi.org/10.1016/j.heli{sh}{nl}yon.2021.e06543{nl}"
            f"[57] A soft hyphen with nothing after it https://doi.org/10.1007/978{sh}{nl}[58] Next{nl}"
            f"[59] A hyphen and a soft one: https://doi.org/10.1007/s12010-018-{sh}2838-{sh}{nl}8{nl}"
            f"[60] A U+2010 and a soft one: https://doi.org/10.1007/978\u2010{sh} {nl}981\u201016\u20108877\u20105_19{nl}")
    assert [c.doi for c in extract_citations(text)] == [
        "10.1007/978-3-030-85603-8_23", "10.1038/s41598-017-08879-x", "10.1016/j.heliyon.2021.e06543",
        "10.1007/s12010-018-2838-8", "10.1007/978-981-16-8877-5_19"]
    assert is_stub("10.1007/978" + sh)


def test_line_starting_with_a_hyphen_continues_the_doi():
    nl = chr(10)
    assert dewrap(f"https://doi.org/10.1007/978-3 {nl}-030-13068-8_131.{nl}[32] S. Hou") == \
        f"https://doi.org/10.1007/978-3-030-13068-8_131.{nl}[32] S. Hou"


def test_control_characters_end_a_cited_doi():
    """3,604 cited DOIs ended in U+0008 or U+0002 (book typesetting), apart from their clean twins."""
    found = extract_citations("[1] A. B, CRC Press (2020). https://doi.org/10.1201/9780367823412-10\x08\n"
                              "[2] C. D, Springer. https://doi.org/10.1201/9781003633266-1\x02 more\n")
    assert [c.doi for c in found] == ["10.1201/9780367823412-10", "10.1201/9781003633266-1"]
