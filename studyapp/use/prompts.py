"""Prompt reading lists (docs/architecture.md L4; `studyapp prompts`).

A prompt is a topic or project description the owner writes as a note in the
vault (`notes/prompts/prompts/<name>.md`, keyed by its file stem). It is ranked
against the library into a reading list (use/export_prompts.py writes it).

Parsing (`parse_prompt`):
- a leading block of `# Key: value` lines (with `#   ` continuation lines) is
  a header: Topic, Project, Goal and Anchor are content (Goal and Anchor count
  twice, being the most concentrated statement); Period, Status, Repo, Use,
  Note and the rest are bookkeeping, dropped;
- sections start at markdown headings and at all-caps paragraph labels
  ("PURPOSE. ..."); a section of a few words joins the next one;
- URLs, e-mail addresses, paths, dates, inline code and LaTeX are removed.

Ranking (`Ranker`), three signals per document, blended with `Params`:
- text: cosine with the whole prompt, damped: stems in fewer than df_min
  documents are dropped and every term's weight is capped at the cap_q
  quantile, so one rare word ("gitignore" in a resume) can't carry a document
  (plain TF-IDF over a 1,000-term prompt lets a few rare words dominate);
- coverage: each section's cosine divided by its best document's, averaged
  over the sections: a document has to match much of the prompt;
- concepts: the prompt's concepts, found the way the tagger finds them in a
  chunk (label hits and profile cosine, index/tagger.py), weighted by
  concept IDF; a document scores the weighted share it is tagged with.

The owner's judgements (prompt_judgments: ticks in the results notes, or a
curated list imported once) are applied when the list is written, never in
`scores`, so `evaluate` measures the ranker itself. `evaluate` compares it
with the V2/V3 results for the same prompts (prompt_baseline) on those
judgements; `grid` searches Params on them.
"""
from __future__ import annotations

import itertools
import math
import re
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import scipy.sparse as sp

from studyapp.use.query import Index, prompt_vector

PROMPT_CONCEPTS = 20
MIN_SECTION_WORDS = 12          # a shorter section (a heading over a sub-heading) joins the next one
BASELINE_TOP = 50               # V2/V3 results kept per prompt and engine
CONTENT_KEYS = {"topic", "project", "goal", "anchor", "anchor text"}
DOUBLE_KEYS = {"goal", "anchor", "anchor text"}
ENGINE_KIND = {"v2": "book", "v3": "article"}


@dataclass(frozen=True)
class Params:
    # Chosen by `grid` on the curated lists (2026-12-06): recall@30 0.12 -> 0.25 (test-engineer books),
    # 0.09 -> 0.16 (its articles); many settings tie on two judged prompts. Re-tune as ticks accumulate.
    w_text: float = 0.4
    w_cover: float = 0.2
    w_concepts: float = 0.2
    w_title: float = 0.4        # cosine of the prompt with the document's title
    df_min: int = 5             # prompt stems in fewer documents are ignored
    cap_q: float = 0.8          # each prompt term's weight is capped at this quantile of the weights


# --- parsing -------------------------------------------------------------------------

@dataclass
class Section:
    title: str
    text: str
    named: bool = True          # the title is the prompt's own heading (not "Introduction"/"Goal"), so it is text too

    @property
    def content(self) -> str:
        return f"{self.title}. {self.text}" if self.named else self.text


@dataclass
class PromptSpec:
    key: str
    header: str                 # the content header lines, Goal and Anchor twice
    sections: list[Section]

    @property
    def text(self) -> str:
        return "\n".join(s.content for s in self.sections)


_HEADER_RE = re.compile(r"^#\s+([A-Za-z][A-Za-z ]{0,24}?)\s*:\s*(.*)$")
_CONTINUATION_RE = re.compile(r"^#\s{2,}(\S.*)$")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
_LABEL_RE = re.compile(r"^([A-Z][A-Z&/ -]{2,40})\.\s+(.*)$")          # "PURPOSE. A personal search engine..."
_CAPS_LINE_RE = re.compile(r"^\s*([A-Z][A-Z&/ -]{2,40}[A-Z])\s*$")      # "TECHNICAL SKILLS" on its own line
TITLE_WORDS = 8                 # a leading `#` line this short, without a colon, is a title; longer ones are comments
_NOISE = [re.compile(p) for p in (
    r"`[^`\n]*`",                                   # inline code
    r"\$[^$\n]+\$",                                 # LaTeX
    r"\b(?:https?://|www\.)\S+",                    # URLs
    r"\b[\w.+-]+@[\w-]+\.[\w.]+\b",                 # e-mail addresses
    r"\b[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|ca|edu|gov)\b(?:/\S*)?",   # bare domains (github.com/...)
    r"[A-Za-z]:\\\S*",                              # Windows paths
    r"\S*/\S*/\S*",                                 # paths with two slashes
    r"\b\d{4}-\d{2}(?:-\d{2})?\b",                  # dates
)]
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def clean(text: str) -> str:
    text = _LINK_RE.sub(r"\1", text)
    for pattern in _NOISE:
        text = pattern.sub(" ", text)
    return text


def parse_prompt(text: str, key: str = "") -> PromptSpec:
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[0].strip() == "---":                    # YAML frontmatter
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
        lines = lines[end + 1:]
    header: list[str] = []
    current_key: str | None = None
    i = 0
    while i < len(lines) and (lines[i].startswith("#") or not lines[i].strip()):
        line = lines[i]
        m = _HEADER_RE.match(line)
        if m:
            current_key = m.group(1).strip().lower()
            if current_key in CONTENT_KEYS:
                header.extend([m.group(2)] * (2 if current_key in DOUBLE_KEYS else 1))
        elif (c := _CONTINUATION_RE.match(line)) and current_key is not None:
            if current_key in CONTENT_KEYS:
                header.extend([c.group(1)] * (2 if current_key in DOUBLE_KEYS else 1))
        elif line.strip():
            words = line.lstrip("#").split()
            if len(words) <= TITLE_WORDS and ":" not in line:
                break                                           # a title heading: the body starts here
            # otherwise a comment ("# Write your query below ...", examples/PROMPT.txt): dropped
        i += 1

    sections: list[Section] = [Section("", "")]
    for line in lines[i:]:
        heading = _HEADING_RE.match(line) or _CAPS_LINE_RE.match(line)
        label = None if heading else _LABEL_RE.match(line)
        if heading:
            sections.append(Section(clean(heading.group(1)).strip(" *_").capitalize()
                                    if heading.re is _CAPS_LINE_RE else clean(heading.group(1)).strip(" *_"), ""))
        elif label:
            sections.append(Section(label.group(1).strip().capitalize(), clean(label.group(2)) + "\n"))
        else:
            sections[-1].text += clean(line) + "\n"
    sections[0].title, sections[0].named = "Introduction", False
    if len(sections) == 1:                                      # no headings: the paragraphs are the sections
        sections = [Section(_paragraph_title(par), par, False)
                    for par in re.split(r"\n\s*\n", sections[0].text) if par.strip()] or sections
    merged: list[Section] = []
    carry = ""                                                  # a short section's words, for the next one
    for s in sections:
        body = f"{carry}\n{s.text}".strip()
        if len(f"{s.title} {body}".split()) < MIN_SECTION_WORDS:
            carry = f"{carry} {s.content}".strip()
            continue
        merged.append(Section(s.title, body, s.named))
        carry = ""
    if carry:
        if merged:
            merged[-1].text += "\n" + carry
        else:
            merged.append(Section("Introduction", carry, False))
    head = clean("\n".join(header)).strip()
    if head:
        merged.insert(0, Section("Goal", head, False))
    return PromptSpec(key, head, merged)


def _paragraph_title(text: str) -> str:
    """A paragraph's opening label ("Metrology and calibration.") or its first words."""
    first = text.strip().split(".", 1)[0]
    words = first.split()
    return first if len(words) <= 6 else " ".join(words[:5]) + "…"


def read_spec(path: Path) -> PromptSpec:
    return parse_prompt(path.read_text(encoding="utf-8"), path.stem)


# --- ranking -----------------------------------------------------------------------

@dataclass
class Scores:
    total: np.ndarray           # per index row
    text: np.ndarray
    cover: np.ndarray
    concepts: np.ndarray
    title: np.ndarray           # cosine of the prompt with the document's title
    section: np.ndarray         # rows x sections, each section's cosine / its best
    query: np.ndarray           # the damped whole-prompt vector (for passages)
    prompt_concepts: list[tuple[int, float]]


def reblend(s: Scores, params: Params) -> Scores:
    """The total for other weights (the signals don't depend on them)."""
    def scaled(x: np.ndarray) -> np.ndarray:
        top = float(x.max(initial=0))
        return x / top if top > 0 else x

    total = (params.w_text * scaled(s.text) + params.w_cover * s.cover + params.w_concepts * scaled(s.concepts)
             + params.w_title * scaled(s.title))
    return replace(s, total=total)


class Ranker:
    """Everything a prompt is scored against, loaded once for many prompts."""

    def __init__(self, conn: sqlite3.Connection, index: Index, profiles=None):
        from studyapp.index.related import concept_matrices
        from studyapp.index.tagger import Params as TagParams
        from studyapp.index.tagger import Vectorizer, load_lexicon

        self.conn, self.index = conn, index
        self.row = {d: i for i, d in enumerate(index.doc_ids)}
        kind = dict(conn.execute("SELECT doc_id, kind FROM documents"))
        self.kinds = np.array([kind.get(d) for d in index.doc_ids])
        self.df = np.bincount(index.matrix.indices, minlength=len(index.stems))
        self.lexicon = load_lexicon(conn)
        self.vectorizer = Vectorizer(index.stems, index.idf, profiles) if profiles is not None and profiles.concept_ids else None
        self.tag = TagParams()
        self.weight = dict(conn.execute("SELECT concept_id, weight FROM concept_stats"))
        _, member = concept_matrices(conn, self.row)
        self.member = member.tocsc()                            # rows x concept ids (column = concept id)
        self.titles = self._title_matrix(conn)

    def _title_matrix(self, conn: sqlite3.Connection) -> sp.csr_matrix:
        """Each document's title, weighted like the index (rows x stems, L2-normalized)."""
        from studyapp.text import tokenize
        from studyapp.use.display import display_title

        title = dict(conn.execute("SELECT doc_id, title FROM documents"))
        rows, cols, vals = [], [], []
        for r, d in enumerate(self.index.doc_ids):
            w = {}
            for stem, f in tokenize(display_title(title.get(d), d).replace("-", " ")).items():
                c = self.index.col.get(stem)
                if c is not None:
                    w[c] = (1 + math.log(f)) * float(self.index.idf[c])
            norm = math.sqrt(sum(v * v for v in w.values()))
            for c, v in w.items():
                rows.append(r), cols.append(c), vals.append(v / norm)
        return sp.csr_matrix((vals, (rows, cols)), shape=(len(self.index.doc_ids), len(self.index.stems)))

    def query(self, text: str, params: Params) -> np.ndarray:
        q, _, _ = prompt_vector(self.index, text)
        if not q.any():
            return q
        q = q.copy()
        q[self.df < params.df_min] = 0
        nz = q[q > 0]
        if len(nz) and params.cap_q < 1:
            np.minimum(q, np.quantile(nz, params.cap_q), out=q)
        norm = float(np.linalg.norm(q))
        return q / norm if norm else q

    def concepts(self, text: str) -> list[tuple[int, float]]:
        """The prompt's concepts and weights, as the tagger would score a chunk."""
        lex = self.lexicon.count(text)
        vec: dict[int, float] = {}
        if self.vectorizer is not None:
            cos = self.vectorizer.cosines([text])[0]
            vec = {c: float(cos[j]) for j, c in enumerate(self.vectorizer.concept_ids) if cos[j] > 0}
        out = []
        for c in set(lex) | set(vec):
            n, v = lex.get(c, 0), vec.get(c, 0.0)
            if n >= 1 or v >= self.tag.tau:
                out.append((c, (self.tag.alpha * math.log1p(n) + self.tag.beta * v) * self.weight.get(c, 1.0)))
        out.sort(key=lambda x: (-x[1], x[0]))
        return out[:PROMPT_CONCEPTS]

    def scores(self, spec: PromptSpec, params: Params = Params()) -> Scores:
        texts = [spec.text, *(s.content for s in spec.sections)]
        qs = [self.query(t, params) for t in texts]
        nz = [np.flatnonzero(q) for q in qs]
        cols = sp.csc_matrix((np.concatenate([q[i] for q, i in zip(qs, nz)]),
                              (np.concatenate(nz), np.repeat(np.arange(len(qs)), [len(i) for i in nz]))),
                             shape=(len(self.index.stems), len(qs)))
        prod = (self.index.matrix @ cols).toarray()
        text = prod[:, 0]
        sec = prod[:, 1:]
        best = sec.max(axis=0) if sec.size else np.zeros(0)
        sec = np.divide(sec, best, out=np.zeros_like(sec), where=best > 0)
        live = int((best > 0).sum())
        cover = sec.sum(axis=1) / live if live else np.zeros(len(text))
        found = self.concepts(spec.text)
        concepts = np.zeros(len(text))
        total_w = sum(w for _, w in found)
        if found and total_w:
            ids = [c for c, _ in found if c < self.member.shape[1]]
            w = np.array([dict(found)[c] for c in ids])
            if ids:
                concepts = np.asarray(self.member[:, ids] @ w).ravel() / total_w
        title = self.titles @ qs[0]
        return reblend(Scores(np.zeros(len(text)), text, cover, concepts, title, sec, qs[0], found), params)

    def top(self, scores: Scores, kind: str, n: int | None, *, exclude: set[str] = frozenset()) -> list[str]:
        order = np.argsort(-scores.total, kind="stable")
        out = []
        for r in order:
            if self.kinds[r] != kind or scores.total[r] <= 0:
                continue
            d = self.index.doc_ids[r]
            if d in exclude:
                continue
            out.append(d)
            if n is not None and len(out) >= n:
                break
        return out


# --- judgements, baseline, evaluation ---------------------------------------------

def judgments(conn: sqlite3.Connection, prompt: str, source: str | None = None) -> dict[str, str]:
    q = "SELECT doc_id, verdict FROM prompt_judgments WHERE prompt = ?" + (" AND source = ?" if source else "")
    return dict(conn.execute(q, (prompt, source) if source else (prompt,)))


def baseline(conn: sqlite3.Connection, prompt: str, engine: str) -> list[str]:
    return [d for (d,) in conn.execute("SELECT doc_id FROM prompt_baseline WHERE prompt = ? AND engine = ? ORDER BY rank",
                                       (prompt, engine))]


def metrics(ranked: list[str], judged: dict[str, str], k: int) -> tuple[float | None, float | None, int]:
    """(precision among judged documents in the top k, recall of the relevant
    ones, how many of the top k are judged)."""
    top = ranked[:k]
    rel = [d for d in top if judged.get(d) == "relevant"]
    seen = [d for d in top if d in judged]
    total_rel = sum(v == "relevant" for v in judged.values())
    return (len(rel) / len(seen) if seen else None, len(rel) / total_rel if total_rel else None, len(seen))


@dataclass
class EvalRow:
    prompt: str
    kind: str
    engine: str
    p10: float | None
    p30: float | None
    r30: float | None
    judged30: int
    relevant: int


def evaluate(conn: sqlite3.Connection, ranker: Ranker, specs: dict[str, PromptSpec], params: Params = Params(),
             k: int = 30) -> list[EvalRow]:
    """V4 against the V2/V3 baseline, per judged prompt and kind."""
    return evaluate_scores(conn, ranker, {p: ranker.scores(s, params) for p, s in specs.items()
                                          if judgments(conn, p)}, k)


def evaluate_scores(conn: sqlite3.Connection, ranker: Ranker, scored: dict[str, Scores], k: int = 30) -> list[EvalRow]:
    kind_of = dict(conn.execute("SELECT doc_id, kind FROM documents"))
    rows = []
    for prompt, s in sorted(scored.items()):
        judged = judgments(conn, prompt)
        for engine, kind in ENGINE_KIND.items():
            mine = {d: v for d, v in judged.items() if kind_of.get(d) == kind}
            if not mine:
                continue
            rel = sum(v == "relevant" for v in mine.values())
            for name, ranked in (("v4", ranker.top(s, kind, None)), (engine, baseline(conn, prompt, engine))):
                if name != "v4" and not ranked:
                    continue
                p10 = metrics(ranked, mine, 10)[0]
                p30, r30, seen = metrics(ranked, mine, k)
                rows.append(EvalRow(prompt, kind, name, p10, p30, r30, seen, rel))
    return rows


def objective(rows: list[EvalRow]) -> float:
    """V4's mean recall@30, plus its mean judged precision@30 once there are
    'not relevant' judgements (with relevant ones only, precision is 1)."""
    mine = [r for r in rows if r.engine == "v4"]
    recall = [r.r30 for r in mine if r.r30 is not None]
    precision = [r.p30 for r in mine if r.p30 is not None]
    score = float(np.mean(recall)) if recall else 0.0
    if any(p < 1 for p in precision):
        score += float(np.mean(precision))
    return score


GRID = {"w_text": (0.2, 0.4, 0.6), "w_cover": (0.0, 0.2, 0.4), "w_concepts": (0.0, 0.2, 0.4),
        "w_title": (0.0, 0.2, 0.4, 0.6, 0.8), "df_min": (1, 5), "cap_q": (1.0, 0.9, 0.8, 0.7, 0.6)}


def grid(conn: sqlite3.Connection, ranker: Ranker, specs: dict[str, PromptSpec]) -> list[tuple[float, Params]]:
    """Every GRID combination on the judged prompts, best first. The signals
    depend only on df_min and cap_q, so they are computed once per pair."""
    judged = {p: s for p, s in specs.items() if judgments(conn, p)}
    out = []
    for df_min, cap_q in itertools.product(GRID["df_min"], GRID["cap_q"]):
        base = Params(df_min=df_min, cap_q=cap_q)
        signals = {p: ranker.scores(s, base) for p, s in judged.items()}
        for wt, wc, wk, wn in itertools.product(GRID["w_text"], GRID["w_cover"], GRID["w_concepts"], GRID["w_title"]):
            params = replace(base, w_text=wt, w_cover=wc, w_concepts=wk, w_title=wn)
            rows = evaluate_scores(conn, ranker, {p: reblend(s, params) for p, s in signals.items()})
            out.append((objective(rows), params))
    out.sort(key=lambda x: -x[0])
    return out


# --- imports (once) ----------------------------------------------------------------

_V2_RE = re.compile(r"^Name: \[\[([0-9a-f]{64})\]\]")
_V2_SCORE_RE = re.compile(r"^Distance: ([\d.]+)")
_V3_RE = re.compile(r"^\s*(\d+)\s+([\d.]+)\s+([0-9a-f]{64})\.pdf\b")


def prompt_key(file_stem: str) -> str:
    """'prompt - fuel cells_output' -> 'fuel cells'."""
    stem = re.sub(r"_(output|articles)$", "", file_stem)
    return stem[len("prompt - "):] if stem.startswith("prompt - ") else stem


def import_baseline(conn: sqlite3.Connection, results_dir: Path, top: int = BASELINE_TOP) -> dict[str, int]:
    """The V2 (`*_output.txt`) and V3 (`*_articles.txt`) results: rows per prompt and engine."""
    known = {d for (d,) in conn.execute("SELECT doc_id FROM documents")}
    counts: dict[str, int] = {}
    for path in sorted(results_dir.glob("*.txt")):
        engine = "v2" if path.stem.endswith("_output") else "v3" if path.stem.endswith("_articles") else None
        if engine is None:
            continue
        hits: list[tuple[str, float | None]] = []
        score = None
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if engine == "v2":
                if m := _V2_SCORE_RE.match(line):
                    score = float(m.group(1))
                elif m := _V2_RE.match(line):
                    hits.append((m.group(1), score))
            elif m := _V3_RE.match(line):
                hits.append((m.group(3), float(m.group(2))))
        hits = [(d, s) for d, s in dict(hits).items() if d in known][:top]
        prompt = prompt_key(path.stem)
        with conn:
            conn.execute("DELETE FROM prompt_baseline WHERE prompt = ? AND engine = ?", (prompt, engine))
            conn.executemany("INSERT INTO prompt_baseline VALUES (?, ?, ?, ?, ?)",
                             [(prompt, engine, r, d, s) for r, (d, s) in enumerate(hits, 1)])
        counts[f"{prompt} ({engine})"] = len(hits)
    return counts


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[-_]+", " ", text)).strip().casefold()


_BOOK_LINE_RE = re.compile(r"^- \*\*(.+?)\*\*")
_ARTICLE_LINE_RE = re.compile(r"^- (?!\*\*)(.+?)\s+_\(r\d+")


def import_list(conn: sqlite3.Connection, prompt: str, path: Path) -> tuple[int, list[str]]:
    """A curated reading list's entries as 'relevant' judgements (source
    'curated'; an owner's verdict on the same document wins). Books by title,
    articles by the cut download-name prefix the list shows; a title several
    documents share goes to the one the V2/V3 results listed. Returns (stored,
    lines that matched no document or more than one)."""
    titles: dict[str, set[str]] = {}
    names: list[tuple[str, str]] = []
    for doc_id, kind, title in conn.execute("SELECT doc_id, kind, title FROM documents"):
        if title:
            titles.setdefault(_norm(title), set()).add(doc_id)
            if kind == "article":
                names.append((_norm(title), doc_id))
    for doc_id, source, name in conn.execute("SELECT doc_id, source, name FROM file_names"):
        stem = name[:-4] if name.lower().endswith(".pdf") else name
        if source == "books":
            titles.setdefault(_norm(stem), set()).add(doc_id)
        else:
            names.append((_norm(stem), doc_id))
    listed = {d for (d,) in conn.execute("SELECT doc_id FROM prompt_baseline WHERE prompt = ?", (prompt,))}
    found, missed = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        if m := _BOOK_LINE_RE.match(line):
            hit = titles.get(_norm(m.group(1)), set())
        elif m := _ARTICLE_LINE_RE.match(line):
            prefix = _norm(m.group(1))
            hit = {d for n, d in names if n.startswith(prefix)}
        else:
            continue
        if len(hit) > 1 and len(hit & listed) == 1:     # several copies: the one the old engine listed
            hit &= listed
        (found if len(hit) == 1 else missed).append(next(iter(hit)) if len(hit) == 1 else m.group(1))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn:
        conn.executemany("INSERT INTO prompt_judgments VALUES (?, ?, 'relevant', 'curated', ?) "
                         "ON CONFLICT(prompt, doc_id) DO NOTHING", [(prompt, d, now) for d in dict.fromkeys(found)])
    return len(set(found)), missed


@dataclass
class TickChange:
    added: int = 0
    removed: int = 0
    changed: list[str] = field(default_factory=list)


def apply_ticks(conn: sqlite3.Connection, prompt: str, ticks: dict[str, str | None]) -> TickChange:
    """The owner's ticks from a results note: 'relevant', 'irrelevant', or None
    (unticked: an owner verdict is withdrawn; a curated one stays)."""
    result = TickChange()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    owner = judgments(conn, prompt, "owner")
    with conn:
        for doc_id, verdict in ticks.items():
            if verdict is None:
                if doc_id in owner:
                    conn.execute("DELETE FROM prompt_judgments WHERE prompt = ? AND doc_id = ? AND source = 'owner'",
                                 (prompt, doc_id))
                    result.removed += 1
            elif owner.get(doc_id) != verdict:
                conn.execute("INSERT INTO prompt_judgments VALUES (?, ?, ?, 'owner', ?) "
                             "ON CONFLICT(prompt, doc_id) DO UPDATE SET verdict = excluded.verdict, "
                             "source = 'owner', at = excluded.at", (prompt, doc_id, verdict, now))
                result.added += 1
    return result
