"""Prompt reading lists in the vault (`studyapp prompts`; ranking: use/prompts.py).

    <vault>/prompts/prompts/<name>.md    the owner's prompt: read, never written
    <vault>/prompts/results/<name>.md    its reading list, generated
    <vault>/prompts/results/INDEX.md     one line per prompt

A results note lists the best books and articles for its prompt, each with
the sections and concepts it matches and its best page. Every entry is a
checkbox: `[x]` relevant, `[-]` not relevant. Before a note is regenerated its
ticks are read back into prompt_judgments (owner data: kept across runs;
unticking withdraws a verdict), so they are never lost and become the test
set for `studyapp prompts --eval`. Documents marked not relevant leave the
list (shown at the end, where unticking brings them back); documents marked
relevant always stay. The V2/V3 results the list doesn't include are listed
too (their top PEEK per kind), so the owner judges both engines' picks.

Entries are matched to documents by their position against the doc_id lists
in the note's frontmatter, or by link target when lines were added or
removed. Links use the export's note names (use/export_obsidian.py), so they
resolve once `studyapp export` has run. As everywhere, whatever the owner
writes below MARKER is kept.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote

from studyapp.use.export_obsidian import (FOLDER, MARKER, _allocate, _escape, _frontmatter, _load_concepts, _load_docs,
                                          _owner_tail, _write, safe_name)
from studyapp.use.passages import best_passage
from studyapp.use.prompts import (ENGINE_KIND, Params, Ranker, apply_ticks, baseline, judgments, read_spec)

PEEK = 10                   # V2/V3 results shown per kind when V4's list doesn't have them
PASSAGES = 10               # entries per kind with their best page (~0.1 s each: a whole book's text is read)
SNIPPET = 220
LISTS = ("books", "articles", "baseline", "rejected")      # frontmatter lists, in the order they are shown
_TICK_RE = re.compile(r"^- \[(.)\] (?:\d+\. )?\[[^\]]*(?:\\\][^\]]*)*\]\(\.\./\.\./(books|articles)/([^)]*)\.md\)")
_VERDICT = {"x": "relevant", "X": "relevant", "-": "irrelevant", " ": None}
_MARK = {"relevant": "x", "irrelevant": "-", None: " "}


@dataclass
class PromptExportResult:
    prompts: int = 0
    written: int = 0
    unchanged: int = 0
    ticks_added: int = 0
    ticks_removed: int = 0
    skipped: list[Path] = field(default_factory=list)      # an owner's file where a results note goes
    stale: list[Path] = field(default_factory=list)        # results notes whose prompt is gone


def prompt_files(vault: Path) -> list[Path]:
    folder = vault / "prompts" / "prompts"
    return sorted(p for p in folder.glob("*.md") if p.is_file()) if folder.is_dir() else []


def read_ticks(path: Path, name_to_doc: dict[str, str]) -> dict[str, str | None] | None:
    """doc_id -> verdict from an existing results note (None: unticked);
    None when there is no note or it isn't one this program wrote."""
    try:
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    except FileNotFoundError:
        return None
    head = text.split(MARKER, 1)[0]
    if MARKER not in text or not head.startswith("---\n"):
        return None
    end = head.find("\n---\n", 3)
    listed: list[str] = []
    for line in head[4:end].splitlines():
        key, _, value = line.partition(": ")
        if key in LISTS:
            listed.extend(json.loads(value))
    lines = [(m.group(1), unquote(m.group(3))) for m in map(_TICK_RE.match, head[end:].splitlines()) if m]
    ticks: dict[str, str | None] = {}
    by_position = len(lines) == len(listed)
    for i, (mark, name) in enumerate(lines):
        if mark not in _VERDICT:
            continue                                    # another status: left as it is
        doc_id = listed[i] if by_position else name_to_doc.get(name)
        if doc_id:
            ticks[doc_id] = _VERDICT[mark]
    return ticks


def _doc_link(d, name: str) -> str:
    return f"[{_escape(d.title)}](../../{FOLDER[d.kind]}/{quote(name)}.md)"


def _concept_link(c) -> str:
    return f"[{_escape(c.label)}](../../concepts/{quote(c.name)}.md)"


def _entry(n: int | None, mark: str, d, extra: list[str], detail: str | None) -> list[str]:
    head = f"- [{mark}] " + (f"{n}. " if n else "") + _doc_link(d, d.name) + (" · " + " · ".join(extra) if extra else "")
    return [head] + ([f"  {detail}"] if detail else [])


def export_prompts(conn: sqlite3.Connection, ranker: Ranker, vault: Path, *, top: int = 30,
                   params: Params = Params(), passages: bool = True, progress=None) -> PromptExportResult:
    result = PromptExportResult()
    files = prompt_files(vault)
    out_dir = vault / "prompts" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    concepts_list, docs_list = _load_concepts(conn), _load_docs(conn, ("book", "article"))
    _allocate(concepts_list, docs_list)                 # the export's names: links resolve to its notes
    concepts = {c.concept_id: c for c in concepts_list}
    docs = {d.doc_id: d for d in docs_list}
    name_to_doc = {d.name: d.doc_id for d in docs_list}
    member = ranker.member.tocsr()
    written: set[Path] = set()

    index_lines = ["# Reading lists", "", "One per prompt in `prompts/prompts/`, generated by `studyapp prompts`. "
                   "Tick `[x]` relevant or `[-]` not relevant: your ticks are kept and tune the ranking.", ""]
    for i, path in enumerate(files, 1):
        key = path.stem
        note = out_dir / f"{safe_name(key)}.md"
        ticks = read_ticks(note, name_to_doc)
        if ticks:
            change = apply_ticks(conn, key, ticks)
            result.ticks_added += change.added
            result.ticks_removed += change.removed
        owner = judgments(conn, key, "owner")
        curated = {d for d, v in judgments(conn, key, "curated").items() if v == "relevant"}
        rejected = {d for d, v in owner.items() if v == "irrelevant"}
        keep = {d for d, v in owner.items() if v == "relevant"}

        spec = read_spec(path)
        s = ranker.scores(spec, params)
        lists: dict[str, list[str]] = {}
        for kind in ("book", "article"):
            ids = ranker.top(s, kind, top, exclude=rejected)
            extra = [d for d in keep if d in docs and docs[d].kind == kind and d not in ids]
            lists[FOLDER[kind]] = ids + sorted(extra, key=lambda d: -s.total[ranker.row[d]] if d in ranker.row else 0)
        shown = {d for ids in lists.values() for d in ids}
        lists["baseline"] = [d for engine, kind in ENGINE_KIND.items()
                             for d in [x for x in baseline(conn, key, engine) if x not in shown and x not in rejected
                                       and x in docs][:PEEK]]
        lists["rejected"] = sorted((d for d in rejected if d in docs), key=lambda d: docs[d].title.casefold())

        prompt_concepts = [c for c, _ in s.prompt_concepts]

        def why(d: str, n: int | None) -> tuple[list[str], str | None]:
            r = ranker.row.get(d)
            if r is None:
                return ["not in the index"], None
            extra = [f"{s.total[r]:.2f}"]
            secs = [j for j in (-s.section[r]).argsort()[:3] if s.section[r, j] >= 0.5]
            if secs:
                extra.append(" ".join(f"§{j + 1}" for j in sorted(secs)))
            if d in curated:
                extra.append("on your curated list")
            have = [c for c in prompt_concepts if c < member.shape[1] and member[r, c]]
            parts = []
            if passages and n is not None and n <= PASSAGES:
                p = best_passage(conn, ranker.index, s.query, d)
                if p:
                    page = f"p. {p.page}: " if p.page else ""
                    snippet = p.snippet if len(p.snippet) <= SNIPPET else p.snippet[:SNIPPET].rsplit(" ", 1)[0] + "…"
                    parts.append(f'{page}"{_escape(snippet)}"')
            if have:
                parts.append("shares " + ", ".join(_concept_link(concepts[c]) if c in concepts else str(c) for c in have[:4]))
            return extra, " · ".join(parts) or None

        body = [f"# Reading list: {_escape(key)}", "",
                f"Prompt: [{_escape(key)}](../prompts/{quote(path.name)}) · generated by `studyapp prompts`. "
                "Tick `[x]` relevant or `[-]` not relevant; your ticks are kept across runs and used to tune the ranking.",
                ""]
        if prompt_concepts:
            body.append("**Concepts:** " + ", ".join(_concept_link(concepts[c]) if c in concepts else str(c)
                                                     for c in prompt_concepts) + "  ")
        body.append("**Sections:** " + " · ".join(f"§{j + 1} {_escape(sec.title)}" for j, sec in enumerate(spec.sections)))
        for folder, label in (("books", "Books"), ("articles", "Articles")):
            body += ["", f"## {label}", ""]
            for n, d in enumerate(lists[folder], 1):
                extra, detail = why(d, n)
                body += _entry(n, _MARK[owner.get(d)], docs[d], extra, detail)
            if not lists[folder]:
                body.append("_nothing matched_")
        if lists["baseline"]:
            body += ["", "## From V2/V3, not in this list", "",
                     "The old engines' top picks this list leaves out: tick them too, to compare the engines.", ""]
            for d in lists["baseline"]:
                extra, _ = why(d, None)
                body += _entry(None, _MARK[owner.get(d)], docs[d], [docs[d].kind] + extra, None)
        if lists["rejected"]:
            body += ["", "## Marked not relevant", "", "Untick one to bring it back.", ""]
            for d in lists["rejected"]:
                body += _entry(None, "-", docs[d], [], None)

        front = _frontmatter({"prompt": key, **{k: lists[k] for k in LISTS}})
        tail = _owner_tail(note)
        if tail is None:                                # an owner's file of that name: never overwritten
            result.skipped.append(note)
        else:
            _write(note, front + "\n".join(body).rstrip("\n") + "\n\n" + MARKER + tail, result)
        written.add(note)
        result.prompts += 1
        n_judged = len([d for d in owner if d in docs])
        index_lines.append(f"- [{_escape(key)}]({quote(note.name)}): {len(lists['books'])} books, "
                           f"{len(lists['articles'])} articles" + (f", {n_judged} judged" if n_judged else ""))
        if progress:
            progress(i, len(files))
    _write(out_dir / "INDEX.md", "\n".join(index_lines) + "\n", result)
    written.add(out_dir / "INDEX.md")
    result.stale = [p for p in sorted(out_dir.glob("*.md")) if p not in written]
    return result
