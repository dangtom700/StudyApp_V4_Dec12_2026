"""The entailment model of stage 5: does one sentence contradict, or follow from, another?

cross-encoder/nli-deberta-v3-base (Apache-2.0), its 8-bit ONNX file, on the
CPU through onnxruntime: no PyTorch. Optional: `studyapp synth --get-models`
downloads it once to data/models/, pinned to one revision and checked by hash;
nothing about the library is sent. Without it, or without the `synth` extra,
relations.py uses its word rules alone.
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from pathlib import Path

import numpy as np

REPO = "cross-encoder/nli-deberta-v3-base"
REVISION = "6c749ce3425cd33b46d187e45b92bbf96ee12ec7"
FILES = {       # file in the repo -> its SHA-256
    "config.json": "897e756eb59d3183adb505952e7910e7cbc7750a43f3b3747a96b688d2b02a47",
    "tokenizer.json": "5124ef2ead1a10a717703bc436de7f353da76d6340e4587719b42b1693707964",
    "onnx/model_quint8_avx2.onnx": "36784d97274ef019db9f54fd16812f9a460e787703658b0f3b2200999692680b",
}
MAX_TOKENS = 512            # the model's limit; two claims of 70 words stay well under it
BATCH = 16


class NoModel(RuntimeError):
    pass


def model_dir(db_path: Path) -> Path:
    return Path(db_path).parent / "models" / REPO.split("/")[1]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def download(directory: Path, progress=None) -> int:
    """Fetch the files that are missing or damaged; returns how many. Each is
    written under a temporary name and moved in once its hash is right."""
    fetched = 0
    for name, sha in FILES.items():
        path = directory / Path(name).name
        if path.is_file() and _sha256(path) == sha:
            continue
        directory.mkdir(parents=True, exist_ok=True)
        if progress:
            progress(name)
        part = path.with_name(path.name + ".part")
        request = urllib.request.Request(f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}",
                                         headers={"User-Agent": "studyapp"})
        with urllib.request.urlopen(request, timeout=60) as r, part.open("wb") as f:
            while block := r.read(1 << 20):
                f.write(block)
        if _sha256(part) != sha:
            part.unlink()
            raise NoModel(f"{name}: the downloaded file is not the expected one; nothing was installed")
        os.replace(part, path)
        fetched += 1
    return fetched


class Nli:
    def __init__(self, directory: Path, threads: int = 4):
        missing = [n for n in FILES if not (directory / Path(n).name).is_file()]
        if missing:
            raise NoModel("the entailment model isn't installed: `studyapp synth --get-models`")
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as e:
            raise NoModel(f"{e.name} isn't installed: `pip install -e .[synth]`") from None
        labels = json.loads((directory / "config.json").read_text(encoding="utf-8"))["id2label"]
        self.labels = [labels[str(i)] for i in range(len(labels))]
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json")).compile()       # tokenizers 1.x
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(directory / "model_quint8_avx2.onnx"), options, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}

    def __call__(self, pairs: list[tuple[str, str]]) -> list[dict[str, float]]:
        """For each (premise, hypothesis): the probability of contradiction, entailment and neutral."""
        order = sorted(range(len(pairs)), key=lambda i: len(pairs[i][0]) + len(pairs[i][1]))      # like lengths together: less padding
        out: list[dict[str, float]] = [{} for _ in pairs]
        for start in range(0, len(order), BATCH):
            part = order[start:start + BATCH]
            coded = [list(e.ids)[:MAX_TOKENS] for e in self.tokenizer.encode_batch([pairs[i] for i in part])]
            ids = np.zeros((len(coded), max(map(len, coded))), np.int64)        # 0 is the model's padding token
            mask = np.zeros_like(ids)
            for r, tokens in enumerate(coded):
                ids[r, :len(tokens)] = tokens
                mask[r, :len(tokens)] = 1
            feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            logits = self.session.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
            p = np.exp(logits - logits.max(axis=1, keepdims=True))
            p /= p.sum(axis=1, keepdims=True)
            for i, row in zip(part, p):
                out[i] = dict(zip(self.labels, map(float, row)))
        return out
