import hashlib

from studyapp.ingest.article_meta import enrich_meta, parse_first_page

# Shaped like the real Elsevier first pages (two-column text: the journal header
# comes out at the end of the page).
ELSEVIER = (
    "Research Paper\n"
    "Water management in PEM fuel cells \n"
    "A. Author a, B. Author b,*\n"
    "A R T I C L E  I N F O  \n"
    "Keywords: \n"
    "Proton exchange membrane fuel cell \n"
    "Water management \n"
    "Dual semi-active tuned mass damper (d-\n"
    "TMDI) \n"
    "Deep bidirectional long short-term memory\n"
    "network\n"
    "AI \n"
    "A B S T R A C T  \n"
    "Liquid water accumulation reduces po\xad\ntential and durability of the stack. This study proposes a "
    "flow-field design that removes water from the cathode channel and validates it on a 5 kW stack.\n"
    "1. Introduction\n"
    "Fuel cells are...\n"
    "Received 2 June 2026; Received in revised form 30 July 2026; Accepted 9 Aug 2026  \n"
    "Contents lists available at ScienceDirect\n"
    "Communications in Nonlinear Science and Numerical \n"
    "Simulation\n"
    "journal homepage: www.elsevier.com/locate/cnsns\n"
)

CONFERENCE = (
    "31st CIRP Conference on Life Cycle Engineering (LCE 2024)\n"
    "Keywords: Large Language Models; Python Code Generation; Statistical Pattern Discovery;\n"
    "Tabular Data Analysis\n"
    "∗Corresponding author.\n"
    "Abstract: We test whether large language models write correct exploratory analysis code for "
    "single-table data, across forty synthetic benchmarks and three model families.\n"
    "© 2024 The Authors.\n"
)

PREPROOF = (
    "Journal Pre-proof\nAdaptive Robust Controller\nF. Qin\nPII:\nS0019-0578(26)00568-9\n"
    "To appear in:\nISA Transactions\nReceived Date:\n13 January 2026\nRevised Date:\n2 November 2026\n"
    "Accepted Date:\n2 November 2026\n"
)


def test_elsevier_first_page():
    m = parse_first_page(ELSEVIER, doi="10.1016/j.cnsns.2026.109123", name="x_2019_y")
    assert m.journal == "Communications in Nonlinear Science and Numerical Simulation"
    assert m.journal_code == "cnsns"
    assert m.year == 2026                                # the DOI's year beats the file name's
    assert (m.received, m.accepted) == ("2026-06-02", "2026-08-09")
    assert m.keywords == ["Proton exchange membrane fuel cell", "Water management",
                          "Dual semi-active tuned mass damper (d-TMDI)",
                          "Deep bidirectional long short-term memory network"]   # "AI": too short
    assert m.abstract.startswith("Liquid water accumulation reduces potential and durability")
    assert m.abstract.endswith("on a 5 kW stack.")      # stops at the introduction


def test_inline_keywords_and_plain_abstract():
    m = parse_first_page(CONFERENCE, name="Some paper_2024")
    assert m.keywords == ["Large Language Models", "Python Code Generation",
                          "Statistical Pattern Discovery", "Tabular Data Analysis"]
    assert m.abstract.startswith("We test whether") and "©" not in m.abstract
    assert m.year == 2024 and m.journal is None


def test_preproof_cover_page():
    m = parse_first_page(PREPROOF, doi="10.1016/j.isatra.2026.11.002")
    assert m.journal == "ISA Transactions"
    assert (m.received, m.accepted) == ("2026-01-13", "2026-11-02")
    assert m.keywords == [] and m.abstract is None


def test_vertical_headers_and_citation_line():
    page = ("Applied Thermal Engineering 306 (2026) 133058\n"
            "A\nR\nT\nI\nC\nL\nE\n I\nN\nF\nO\nKeywords: \nCaptive Power Plants\nWaste Heat Recovery\n"
            "A\nB\nS\nT\nR\nA\nC\nT\n" + "In Bangladesh, captive power plants are crucial in responding to industrial "
            "energy needs and this paper evaluates their performance in detail.\n1. Introduction\n")
    m = parse_first_page(page)
    assert m.journal == "Applied Thermal Engineering" and m.year == 2026
    assert m.keywords == ["Captive Power Plants", "Waste Heat Recovery"]
    assert m.abstract.startswith("In Bangladesh")


def _put_article(conn, doc_id, page1):
    sha = hashlib.sha256(page1.encode()).hexdigest()
    conn.execute("INSERT INTO documents(doc_id, kind, title, doi, text_status, text_source, ingested_at) "
                 "VALUES (?, 'article', 't', '10.1016/j.cnsns.2026.1', 'ok', 'pdf', 'now') "
                 "ON CONFLICT(doc_id) DO NOTHING", (doc_id,))
    conn.execute("INSERT INTO doc_text VALUES (?,?,?) ON CONFLICT(doc_id) DO UPDATE SET "
                 "text_sha256 = excluded.text_sha256, text = excluded.text", (doc_id, sha, page1))
    conn.execute("INSERT OR REPLACE INTO pages VALUES (?, 1, ?)", (doc_id, page1))
    conn.commit()


def test_enrich_meta_is_incremental_and_keeps_mapped_keywords(v4):
    doc = "f" * 64
    _put_article(v4, doc, ELSEVIER)
    r = enrich_meta(v4)
    assert (r.parsed, r.with_journal, r.with_keywords) == (1, 1, 1)
    assert v4.execute("SELECT journal_code, year FROM article_meta").fetchone() == ("cnsns", 2026)
    assert v4.execute("SELECT count(*) FROM doc_keywords WHERE doc_id = ?", (doc,)).fetchone()[0] == 4
    assert enrich_meta(v4).parsed == 0                     # unchanged text: nothing to do

    # M1 maps a keyword; a text change re-parses but keeps that mapping.
    v4.execute("INSERT INTO concepts VALUES (1, 'water management', 'article', 1, 'active')")
    v4.execute("UPDATE doc_keywords SET concept_id = 1 WHERE raw_keyword = 'Water management'")
    _put_article(v4, doc, ELSEVIER.replace("Proton exchange membrane fuel cell \n", ""))
    assert enrich_meta(v4).parsed == 1
    rows = dict(v4.execute("SELECT raw_keyword, concept_id FROM doc_keywords WHERE doc_id = ?", (doc,)))
    assert "Proton exchange membrane fuel cell" not in rows and rows["Water management"] == 1


def test_enrich_year_falls_back_to_the_download_name_not_the_full_title(v4):
    from studyapp.prep.common import record_name
    doc = "e" * 64
    page = "Some conference paper\nAbstract\nWe study cancer incidence.\n1. Introduction\nText."
    _put_article(v4, doc, page)
    v4.execute("UPDATE documents SET doi = NULL, title = 'Sex ratio disparities: an exploration of GLOBOCAN 2022' "
               "WHERE doc_id = ?", (doc,))
    record_name(v4, doc, "articles", "Sex-ratio-disparities-in-the-two-most-common-cance_2026_Journal.pdf")
    v4.commit()
    enrich_meta(v4)
    assert v4.execute("SELECT year FROM article_meta WHERE doc_id = ?", (doc,)).fetchone()[0] == 2026
