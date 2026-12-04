import importlib.util

import pytest

from studyapp.config import load_paths
from studyapp.text import normalize_phrase, tokenize

SAMPLE = (
    "Proton exchange membrane fuel cells (PEMFCs) are promising power sources; "
    "however, their durability cannot yet satisfy automotive targets, et al. noted. "
    "Hydrogen crossover and water management—especially flooding—degrade performance. "
    "Zzzz aaaargh 2024 results show a 15% improvement over the baseline controllers."
)


@pytest.mark.parametrize("raw, expected", [
    ("PEM-Fuel  Cell", "pem fuel cell"),
    ("Model Predictive Control (MPC)", "model predictive control (mpc)"),
    ("state‐of‐the‑art", "state of the art"),   # unicode hyphens
    ("ＰＥＭＦＣ", "pemfc"),             # fullwidth -> NFKC
    ("  li–ion\n battery ", "li ion battery"),          # en dash, newline
])
def test_normalize_phrase(raw, expected):
    assert normalize_phrase(raw) == expected


def test_tokenize_filters_and_stems():
    freq = tokenize(SAMPLE)
    assert freq["cell"] == 1 and freq["fuel"] == 1
    assert "et" not in freq and "al" not in freq          # V3 extra stopwords
    assert "zzzz" not in freq and "aaaargh" not in freq   # repeated-character filter
    assert not any(t.isdigit() for t in freq)              # isalpha
    assert "the" not in freq and "however" not in freq     # stopwords


def _load_v3_tokenize():
    path = load_paths().v3_dir / "src" / "modules" / "word_freq.py"
    if not path.is_file():
        pytest.skip(f"V3 source not found at {path}")
    spec = importlib.util.spec_from_file_location("v3_word_freq", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.tokenize


@pytest.mark.sources
def test_tokenize_matches_v3():
    v3_tokenize = _load_v3_tokenize()
    assert tokenize(SAMPLE) == v3_tokenize(SAMPLE)
