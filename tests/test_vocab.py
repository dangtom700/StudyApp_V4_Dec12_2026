import hashlib

import pytest

from studyapp.vocab.acronyms import AcronymTable, best_long_form, find_pairs
from studyapp.vocab.build import build_vocab, concept_view, find_concept
from studyapp.vocab.cluster import build_vocabulary
from studyapp.vocab.hierarchy import broader_pairs, related_pairs
from studyapp.vocab.normalize import acronym_key, label_key, normalize_keyword, singularize


@pytest.mark.parametrize("word, singular", [
    ("cells", "cell"), ("batteries", "battery"), ("processes", "process"), ("phases", "phase"),
    ("dynamics", "dynamics"), ("chaos", "chaos"), ("atlas", "atlas"), ("analysis", "analysis"), ("gas", "gas"), ("status", "status"), ("series", "series"),
])
def test_singularize(word, singular):
    assert singularize(word) == singular


def test_normalize_keyword():
    assert normalize_keyword("Model Predictive Control (MPC)") == ("model predictive control", "mpc")
    assert normalize_keyword("Proton-Exchange Membrane Fuel Cells (PEMFCs)") == ("proton exchange membrane fuel cell", "pemfc")
    assert normalize_keyword("PEMFC (proton exchange membrane fuel cell)") == ("proton exchange membrane fuel cell", "pemfc")
    assert normalize_keyword("Solid oxide fuel cells (Sofcs)") == ("solid oxide fuel cell", "sofc")
    assert normalize_keyword("Heat/mass transfer").key == "heat mass transfer"
    assert normalize_keyword("AI") == ("", None)                     # <= 2 chars: never a label
    assert label_key("PEM fuel cells") == "pem fuel cell"


def test_acronym_key_strictness():
    assert acronym_key("PEMFCs", strict=True) == "pemfc"
    assert acronym_key("Hydrogen", strict=True) is None
    assert acronym_key("mpc") == "mpc" and acronym_key("mpc", strict=True) is None
    assert acronym_key("MEMS") == "mems"                            # an S that belongs


def test_schwartz_hearst():
    assert best_long_form("PEMFC", "recently proton exchange membrane fuel cells") == \
        "proton exchange membrane fuel cells"
    text = ("Recently, proton exchange membrane fuel cells (PEMFCs) and model predictive control (MPC) "
            "have been combined. The state of charge (SOC) is estimated. Hydrogen (H2) is stored. "
            "We use the method (see Fig. 2).")
    assert [(s, k) for s, k, _ in find_pairs(text)] == [
        ("pemfc", "proton exchange membrane fuel cell"), ("mpc", "model predictive control"), ("soc", "state of charge")]


def _table(pairs):
    from collections import Counter
    counts = {}
    for short, long_key, n in pairs:
        counts.setdefault(short, Counter())[long_key] = n
    return AcronymTable(counts, {})


ACRONYMS = _table([
    ("pemfc", "proton exchange membrane fuel cell", 50), ("pemfc", "polymer electrolyte membrane fuel cell", 12),
    ("pem", "proton exchange membrane", 40), ("mpc", "model predictive control", 90),
    ("soc", "state of charge", 30), ("soc", "solid oxide cell", 6), ("fc", "fuel cell", 20),
])

# The HANDOFF.md variant spread, in miniature.
PEMFC_VARIANTS = ["PEM fuel cell", "PEM fuel cells", "Proton exchange membrane fuel cell", "PEMFC",
                  "Proton exchange membrane fuel cells", "Polymer electrolyte membrane fuel cell",
                  "Proton exchange membrane fuel cell (PEMFC)"]


def _keywords():
    kws = [(f"p{i}", k) for i, k in enumerate(PEMFC_VARIANTS)]
    kws += [(f"f{i}", "Fuel cell") for i in range(4)]
    kws += [(f"m{i}", k) for i, k in enumerate(["Model predictive control", "Model predictive control (MPC)",
                                                 "MPC", "Nonlinear model predictive control"] * 2)]
    kws += [("s1", "State of charge"), ("s2", "SOC"), ("s3", "Solid oxide cell"), ("s4", "Solid oxide cell"),
            ("s5", "Solid oxide cell"), ("x1", "Rare idea")]
    return kws


def test_pemfc_variants_collapse_and_fuel_cell_stays_broader():
    v = build_vocabulary(_keywords(), ACRONYMS)
    pem = v.concepts[v.concept_of_key["pem fuel cell"]]
    assert {normalize_keyword(k).key for k in PEMFC_VARIANTS} | {"pemfc"} <= set(pem.labels)
    assert pem.support == 7 and pem.acronyms == {"pemfc"}
    assert pem.pref == "proton exchange membrane fuel cell"          # the most-used spelling here (3 vs 2)
    assert v.concept_of_key["fuel cell"] != v.concept_of_key["pem fuel cell"]
    mpc = v.concepts[v.concept_of_key["mpc"]]
    assert mpc.pref == "model predictive control" and "nonlinear model predictive control" not in mpc.labels
    # SOC means state of charge here; the rarer expansion is not pulled in.
    assert v.concept_of_key["soc"] == v.concept_of_key["state of charge"] != v.concept_of_key["solid oxide cell"]
    assert all(len(k) > 2 for c in v.concepts for k in c.labels)
    assert {c.pref for c in v.active()} >= {"proton exchange membrane fuel cell", "fuel cell", "model predictive control"}
    assert "rare idea" not in {c.pref for c in v.active()}         # 1 article: candidate


def test_hierarchy():
    labels = {1: ["pem fuel cell", "proton exchange membrane fuel cell"], 2: ["fuel cell"],
              3: ["model predictive control"], 4: ["nonlinear model predictive control"],
              5: ["high temperature pem fuel cell"], 6: ["control"]}
    assert broader_pairs(labels) == [(1, 2), (3, 6), (4, 3), (5, 1)]   # closest parent only
    docs = {f"d{i}": {1, 2} for i in range(4)} | {f"e{i}": {3, 4} for i in range(4)} | {"z": {1, 3}}
    rel = related_pairs(docs, min_count=3)
    assert {(a, b) for a, b, _ in rel} == {(1, 2), (2, 1), (3, 4), (4, 3)}


def _article(conn, doc_id, keywords, text):
    sha = hashlib.sha256(text.encode()).hexdigest()
    conn.execute("INSERT INTO documents(doc_id, kind, text_status, text_source, ingested_at) "
                 "VALUES (?, 'article', 'ok', 'pdf', 'now')", (doc_id,))
    conn.execute("INSERT INTO doc_text VALUES (?,?,?)", (doc_id, sha, text))
    conn.executemany("INSERT INTO doc_keywords(doc_id, raw_keyword) VALUES (?,?)", [(doc_id, k) for k in keywords])


def test_build_vocab_writes_is_incremental_and_keeps_ids_and_rejections(v4):
    text = ("Proton exchange membrane fuel cells (PEMFCs) and model predictive control (MPC) are studied. "
            "The proton exchange membrane (PEM) is thin. MPC is used.")
    polymer = "Polymer electrolyte membrane fuel cells (PEMFCs) are studied."
    for i, k in enumerate(PEMFC_VARIANTS):
        _article(v4, f"{i:064x}", [k, "Fuel cell", "Model predictive control"], polymer if i < 3 else text)
    v4.commit()
    r = build_vocab(v4)
    assert not r.skipped and r.active == 3
    pem = find_concept(v4, "PEMFCs")
    assert pem == find_concept(v4, "polymer electrolyte membrane fuel cell")
    view = concept_view(v4, pem)
    assert view.pref == "proton exchange membrane fuel cell" and [b for _, b in view.broader] == ["fuel cell"]
    assert v4.execute("SELECT count(*) FROM doc_keywords WHERE concept_id IS NULL").fetchone()[0] == 0
    assert v4.execute("SELECT count(*) FROM acronym_pairs WHERE short = 'pemfc'").fetchone()[0] == 2   # both expansions
    assert build_vocab(v4).skipped                                   # inputs unchanged

    # The owner rejects a concept; a rebuild keeps ids and the rejection.
    mpc = find_concept(v4, "MPC")
    assert mpc is not None and mpc == find_concept(v4, "model predictive control")   # text-defined acronym
    v4.execute("UPDATE concepts SET status = 'rejected' WHERE concept_id = ?", (mpc,))
    v4.commit()
    _article(v4, "f" * 64, ["PEM fuel cell", "Digital twin"], text)
    v4.commit()
    assert not build_vocab(v4).skipped
    assert find_concept(v4, "pem fuel cell") == pem and find_concept(v4, "mpc") == mpc
    assert v4.execute("SELECT status FROM concepts WHERE concept_id = ?", (mpc,)).fetchone()[0] == "rejected"
