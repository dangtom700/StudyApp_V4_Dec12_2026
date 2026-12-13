"""Temporal views: concept shares per half-year, rising / falling / new (use/trends.py, `studyapp trends`)."""
import csv
from datetime import date

import pytest

from studyapp import cli
from studyapp.use.export_reports import export_reports
from studyapp.use.trends import ConceptTrend, Trends, half_year, sparkline, trends

PERIODS = ["2023H1", "2023H2", "2024H1", "2024H2", "2025H1", "2025H2", "2026H1", "2026H2"]
STEADY, RISING, FALLING, NEW, SPARSE = 1, 2, 3, 4, 5
TODAY = date(2026, 12, 13)


def _accepted(period: str) -> str:
    return f"{period[:4]}-{'03' if period.endswith('H1') else '09'}-15"


@pytest.fixture
def library(v4):
    v4.executemany("INSERT INTO concepts VALUES (?, ?, 'article', 1, 'active')",
                   [(STEADY, "fuel cell"), (RISING, "digital twin"), (FALLING, "genetic algorithm"),
                    (NEW, "large language model"), (SPARSE, "pyrite")])
    v4.executemany("INSERT INTO concept_labels VALUES (?, ?, 'pref', 1)",
                   [(STEADY, "fuel cell"), (RISING, "digital twin"), (FALLING, "genetic algorithm"),
                    (NEW, "large language model"), (SPARSE, "pyrite"), (NEW, "llm")])
    n = 0

    def article(accepted, concepts, received=None, year=None):
        nonlocal n
        n += 1
        doc = f"{n:064x}"
        v4.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
                   "VALUES (?, 'article', ?, 'ok', 'pdf', 'now')", (doc, f"paper {n}"))
        v4.execute("INSERT INTO article_meta(doc_id, year, received, accepted) VALUES (?, ?, ?, ?)",
                   (doc, year, received, accepted))
        v4.executemany("INSERT INTO doc_keywords VALUES (?, ?, ?)", [(doc, f"kw{c}", c) for c in concepts])
        v4.executemany("INSERT INTO doc_concepts(doc_id, concept_id, score, n_chunks, origin) VALUES (?, ?, 1, 0, 'author')",
                       [(doc, c) for c in concepts])            # as `tag` records author keywords
        return doc

    for i, p in enumerate(PERIODS):
        recent = p.startswith("2026")
        for k in range(10):                                # 10 dated articles a half-year, all on fuel cell
            cs = [STEADY]
            if k < (5 if recent else 1):
                cs.append(RISING)                          # 1 in 10 before, 5 in 10 lately
            if k >= (9 if recent else 5):
                cs.append(FALLING)                         # 5 in 10 before, 1 in 10 lately
            if recent and k in (2, 3, 4):
                cs.append(NEW)                             # only lately: 6 articles
            article(_accepted(p), cs)
    article(_accepted("2023H1"), [SPARSE])                 # outside the trend window: the base stays 1 in 10
    article(_accepted("2023H2"), [SPARSE])
    article(None, [STEADY], received="2023-05-01")         # no accepted date: received is used
    article("2021-06-01", [RISING])                        # before the window
    article(None, [RISING], year=2004)                     # a year alone can't be placed in a half-year
    v4.commit()
    return v4


def _by_id(result):
    return {t.concept_id: t for t in result.concepts}


def test_half_year_and_sparkline():
    assert half_year("2025-06-30") == "2025H1" and half_year("2025-07-01") == "2025H2"
    assert half_year(None) is None and half_year("2025") is None
    assert sparkline([0, 0.5, 1]) == "▁▅█" and sparkline([0, 0]) == "▁▁"


def test_periods_count_dated_articles_and_mark_the_partial_one(library):
    r = trends(library, today=TODAY)
    assert r.periods == PERIODS
    assert r.articles[PERIODS.index("2023H1")] == 12               # 10 + pyrite + one dated by its received date
    assert r.before == 1 and r.undated == 1
    assert r.partial == "2026H2"                                    # it ends after today
    assert trends(library, today=date(2027, 2, 1)).partial is None


def test_status_from_the_recent_share_against_the_base(library):
    by = _by_id(trends(library, today=TODAY))
    assert by[STEADY].status == "steady" and by[STEADY].shares[-1] == 1.0
    assert by[RISING].status == "rising" and by[RISING].change == pytest.approx(2.32, abs=0.02)   # ~log2(0.5 / 0.1)
    assert by[FALLING].status == "falling"
    assert by[NEW].status == "new" and by[NEW].first == "2026-03-15"
    assert by[SPARSE].status == "sparse"
    assert by[RISING].first == "2021-06-01"                         # the earliest dated article, also before the window


def test_owner_rejection_removes_the_article(library):
    docs = [d for (d,) in library.execute("SELECT doc_id FROM doc_keywords WHERE concept_id = ?", (NEW,))]
    library.executemany("INSERT INTO tag_review VALUES (?, ?, 'reject', 'now')", [(d, NEW) for d in docs[:2]])
    assert sum(_by_id(trends(library, today=TODAY))[NEW].counts) == 4


def test_lists_are_ranked_by_change(library):
    r = trends(library, today=TODAY)
    assert [t.concept_id for t in r.listed("rising")] == [RISING]
    assert [t.concept_id for t in r.listed("falling")] == [FALLING]
    assert [t.concept_id for t in r.listed("new")] == [NEW]


def test_a_bigger_move_on_more_articles_ranks_above_a_steeper_one_on_few():
    def t(cid, change, recent, base, status):
        return ConceptTrend(cid, f"c{cid}", [], [], None, recent, base, change, status)
    r = Trends(["2026H1"], [100], concepts=[
        t(1, 1.63, 10, 0, "rising"),         # x3.1 on 10 articles (pyrite, 2026-12-13)
        t(2, 1.32, 21, 4, "rising"),         # x2.5 on 21 (real time control): ranks first
        t(3, -1.6, 1, 7, "falling"),         # /3 from 7 articles
        t(4, -1.3, 23, 41, "falling")])      # /2.5 from 41: ranks first
    assert [c.concept_id for c in r.listed("rising")] == [2, 1]
    assert [c.concept_id for c in r.listed("falling")] == [4, 3]


def test_cli_trends(library, source_paths, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("V4_DB", str(source_paths.db))
    assert cli.main(["trends"]) == 0
    out = capsys.readouterr().out
    assert "digital twin" in out and "genetic algorithm" in out and "large language model" in out
    assert "2026H2*" in out                                         # the partial half-year is marked
    assert cli.main(["trends", "--concept", "LLM"]) == 0            # any label or acronym
    out = capsys.readouterr().out
    assert "large language model" in out and "new" in out and "2026-03-15" in out
    target = tmp_path / "t.csv"
    assert cli.main(["trends", "--csv", str(target)]) == 0
    with open(target, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert {r["label"] for r in rows} >= {"digital twin", "pyrite"} and "2025H1" in rows[0]
    assert "trends" not in cli.LOCKED_COMMANDS


def test_report_note(library, tmp_path):
    res = export_reports(library, tmp_path / "notes")
    text = (tmp_path / "notes" / "reports" / "trends.md").read_text(encoding="utf-8")
    assert "## Rising" in text and "[Digital twin](../concepts/" in text
    assert text.index("## Rising") < text.index("Digital twin") < text.index("## Falling")
    assert "trends.md" in (tmp_path / "notes" / "reports" / "INDEX.md").read_text(encoding="utf-8")
    assert res.written == 5                                         # coverage, acquisitions, trends, queue, index


def test_a_date_after_today_is_not_placed(library):
    """One typo ('Accepted 3 May 2062') stretched the window to 2062 and made nearly
    every concept falling (review, 2026-12-13): such a date counts as undated."""
    doc = "f" * 64
    library.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
                    "VALUES (?, 'article', 'typo', 'ok', 'pdf', 'now')", (doc,))
    library.execute("INSERT INTO article_meta(doc_id, accepted) VALUES (?, '2062-05-03')", (doc,))
    library.execute("INSERT INTO doc_keywords VALUES (?, 'kw', ?)", (doc, STEADY))
    r = trends(library, today=TODAY)
    assert r.periods == PERIODS and r.undated == 2
    assert _by_id(r)[RISING].status == "rising"
