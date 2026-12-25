"""Prompt reading lists: parsing, ranking, ticks, imports, evaluation (use/prompts.py, use/export_prompts.py)."""
import numpy as np
import pytest
import scipy.sparse as sp

from studyapp.use.export_obsidian import MARKER
from studyapp.use.export_prompts import export_prompts, read_ticks
from studyapp.use.prompts import (Params, Ranker, evaluate, import_baseline, import_list, judgments, metrics,
                                  parse_prompt, prompt_key)
from studyapp.use.query import Index, read_prompt

STEMS = ["fuel", "cell", "membran", "water", "hydrogen", "catalyst", "gitignor", "cathod", "pressur", "humid"]
COMMON = [s for s in STEMS if s != "gitignor"]
N = 30
RARE, GOOD = 0, 1                       # document rows: a "gitignore" book and a real fuel-cell book


def _id(i: int) -> str:
    return f"{i:064x}"


def _add(conn, i: int, kind: str, title: str) -> None:
    conn.execute("INSERT INTO documents(doc_id, kind, title, text_status, text_source, ingested_at) "
                 "VALUES (?, ?, ?, 'ok', 'pdf', 'now')", (_id(i), kind, title))


@pytest.fixture
def lib(v4):
    rng = np.random.default_rng(3)
    counts = np.zeros((N, len(STEMS)))
    counts[RARE, STEMS.index("gitignor")] = 5
    counts[RARE, STEMS.index("fuel")] = 1
    counts[GOOD, [STEMS.index(s) for s in ("fuel", "cell", "membran", "water", "hydrogen", "catalyst", "cathod")]] = 3
    for r in range(2, N):
        counts[r, rng.choice([STEMS.index(s) for s in COMMON], size=4, replace=False)] = rng.integers(1, 4, size=4)
    df = (counts > 0).sum(axis=0)
    idf = np.log(N / df)
    m = np.where(counts > 0, 1 + np.log(np.maximum(counts, 1)), 0) * idf
    m /= np.linalg.norm(m, axis=1, keepdims=True)
    for r in range(N):
        _add(v4, r, "book" if r < 20 else "article", f"{'Book' if r < 20 else 'Article'} {r}")
    v4.execute("INSERT INTO concepts VALUES (1, 'pem fuel cell', 'article', 3, 'active')")
    v4.execute("INSERT INTO concept_labels VALUES (1, 'pem fuel cell', 'pref', 3)")
    v4.execute("INSERT INTO concept_stats VALUES (1, 1, 2.0)")
    v4.execute("INSERT INTO doc_concepts VALUES (?, 1, 2.0, 0.5, 3, 0, 'inferred')", (_id(GOOD),))
    v4.commit()
    index = Index(sp.csr_matrix(m), idf, STEMS, {s: i for i, s in enumerate(STEMS)}, [_id(r) for r in range(N)])
    return v4, Ranker(v4, index)


PROMPT = """# Topic: PEM fuel cell water management
# Goal: find books on membrane hydration and cathode catalysts
#       for hydrogen fuel cells
# Repo: github.com/someone/pemfc (local: C:\\work\\pemfc)
# Period: 2026-11-18 to 2026-11-28
# Use: paste into PROMPT.txt

## 1. Membranes and water
Membrane hydration, water balance, humidity and cathode pressure in the PEM fuel cell.

## 2. Catalysts
Cathode catalyst layers, hydrogen oxidation and fuel cell durability, and the catalyst loading.

WORKLOG. Kept the repo tidy with a gitignore gitignore gitignore file on 2026-11-24, see https://x.org/a.
"""


def test_parse_keeps_goal_and_anchor_drops_bookkeeping():
    spec = parse_prompt(PROMPT, "pem")
    assert spec.header.count("membrane hydration") == 2               # Goal counts twice
    assert "hydrogen fuel cells" in spec.header                       # its continuation line too
    assert "github" not in spec.text and "2026" not in spec.text and "paste" not in spec.text
    assert "x.org" not in spec.text and "work" not in spec.text
    assert [s.title for s in spec.sections] == ["Goal", "1. Membranes and water", "2. Catalysts", "Worklog"]
    caps = parse_prompt("Jane Doe\nEDUCATION\nMechatronics degree with control systems and embedded testing courses\n"
                        "TECHNICAL SKILLS\nPID tuning, system identification, PLC ladder logic and model predictive control\n")
    assert [s.title for s in caps.sections] == ["Education", "Technical skills"]   # "Jane Doe" joins the next one


def test_prompt_txt_comments_stay_ignored(tmp_path):
    f = tmp_path / "PROMPT.txt"
    f.write_text("# Write your query below (essay-length is fine), then run:  studyapp query\n"
                 "# Lines starting with # are ignored.  Options: --top N, --all\n\n"
                 "proton exchange membrane fuel cell degradation and water management\n", encoding="utf-8")
    assert read_prompt(f) == "proton exchange membrane fuel cell degradation and water management"


def test_one_rare_word_no_longer_carries_a_document(lib):
    conn, ranker = lib
    spec = parse_prompt(PROMPT, "pem")
    plain = ranker.scores(spec, Params(w_text=1, w_cover=0, w_concepts=0, df_min=1, cap_q=1.0))
    assert ranker.top(plain, "book", 1) == [_id(RARE)]                # plain TF-IDF: "gitignore" wins
    damped = ranker.scores(spec)
    assert ranker.top(damped, "book", 1) == [_id(GOOD)]
    assert damped.cover[GOOD] > damped.cover[RARE]                    # it matches the sections
    assert damped.prompt_concepts and damped.prompt_concepts[0][0] == 1
    assert damped.concepts[GOOD] == pytest.approx(1.0) and damped.concepts[RARE] == 0


def test_ticks_round_trip_and_owner_text_survives(lib, tmp_path):
    conn, ranker = lib
    prompts = tmp_path / "notes" / "prompts" / "prompts"
    prompts.mkdir(parents=True)
    (prompts / "pem.md").write_text(PROMPT, encoding="utf-8")
    r = export_prompts(conn, ranker, tmp_path / "notes", top=5, passages=False)
    results = tmp_path / "notes" / "prompts" / "results"
    note = results / "pem.md"
    assert r.prompts == 1 and note.exists() and (results / "INDEX.md").exists()
    assert (prompts / "pem.md").read_text(encoding="utf-8") == PROMPT          # the prompt is never written
    text = note.read_text(encoding="utf-8")
    assert "Prompt: [pem](../prompts/pem.md)" in text and (note.parent / "../prompts/pem.md").exists()
    assert "- [ ] 1. [Book 1](../../books/Book%201.md)" in text
    first, second = [line for line in text.splitlines() if line.startswith("- [ ] ")][:2]
    second_id = _id(int(second.split("[Book ")[1].split("]")[0]))
    text = text.replace(first, first.replace("- [ ]", "- [x]")).replace(second, second.replace("- [ ]", "- [-]"))
    note.write_text(text + "my own notes\n", encoding="utf-8")
    assert read_ticks(note, {})[_id(GOOD)] == "relevant"

    r = export_prompts(conn, ranker, tmp_path / "notes", top=5, passages=False)
    assert (r.ticks_added, r.ticks_removed) == (2, 0)
    assert judgments(conn, "pem", "owner") == {_id(GOOD): "relevant", second_id: "irrelevant"}
    text = note.read_text(encoding="utf-8")
    assert text.endswith(MARKER + "\nmy own notes\n")
    assert "- [x] 1. [Book 1]" in text
    listed, rejected = text.split("## Marked not relevant")
    link = second.split(" · ")[0].split(". ", 1)[1]                            # "[Book n](../../books/...)"
    assert link not in listed and f"- [-] {link}" in rejected                  # left the list, shown at the end

    note.write_text(text.replace("- [-] ", "- [ ] "), encoding="utf-8")       # untick: back in the list
    r = export_prompts(conn, ranker, tmp_path / "notes", top=5, passages=False)
    assert r.ticks_removed == 1 and judgments(conn, "pem", "owner") == {_id(GOOD): "relevant"}
    assert "## Marked not relevant" not in note.read_text(encoding="utf-8")


def test_imports_and_evaluation(lib, tmp_path):
    conn, ranker = lib
    results = tmp_path / "RESULTS"
    results.mkdir()
    (results / "prompt - pem_output.txt").write_text(
        "Results:\n-----\nID: x\nDistance: 0.59\nRank: 1\nName: [[%s]]\nName2: Book\n-----\n"
        "ID: y\nDistance: 0.40\nRank: 2\nName: [[%s]]\n" % (_id(RARE), "f" * 64), encoding="utf-8")
    (results / "prompt - pem_articles.txt").write_text(
        "Rank    Score  Article / Name\n   1   0.5653  %s.pdf\n               Some-name_2025.pdf\n" % _id(25),
        encoding="utf-8")
    counts = import_baseline(conn, results)
    assert counts == {"pem (v2)": 1, "pem (v3)": 1}                   # an unknown hash is dropped
    assert prompt_key("prompt - project - pemfc design_articles") == "project - pemfc design"

    conn.execute("INSERT INTO file_names VALUES (?, 'articles', 0, 'Optimal-design-of-step-stress-accelerated-degradation-tests_2024_X.pdf')",
                 (_id(22),))
    conn.commit()
    curated = tmp_path / "curated.md"
    curated.write_text("# List\n- **Book 1**  _(rank 1)_\n- **No Such Book**  _(rank 2)_\n"
                       "- Optimal design of step stress accelerated degradation te  _(r2, 0.369)_\n", encoding="utf-8")
    stored, missed = import_list(conn, "pem", curated)
    assert stored == 2 and missed == ["No Such Book"]
    assert judgments(conn, "pem", "curated") == {_id(GOOD): "relevant", _id(22): "relevant"}

    rows = {(r.kind, r.engine): r for r in evaluate(conn, ranker, {"pem": parse_prompt(PROMPT, "pem")})}
    assert rows["book", "v4"].r30 == 1.0                              # the curated book is in V4's top 30
    assert rows["book", "v2"].r30 == 0.0                              # V2's only pick was the gitignore book
    assert metrics(["a", "b", "c"], {"a": "relevant", "c": "irrelevant", "d": "relevant"}, 3) == (0.5, 0.5, 2)
