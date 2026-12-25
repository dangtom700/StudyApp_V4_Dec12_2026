"""Obsidian export (docs/architecture.md L4; `studyapp export`).

    <out>/INDEX.md                    entry point: counts, the three folder indexes
    <out>/concepts/<label>.md         definition, aliases, broader/narrower/related, top books and articles
    <out>/books/<title>.md            metadata, PDF link, concepts (with the page each starts), citations
    <out>/articles/<title>.md         the same, plus journal, year and abstract
    <out>/<folder>/INDEX.md           links to one page per first letter (<folder>-A.md, ...)

Links are relative markdown links (`[PEM fuel cell](../concepts/PEM%20fuel%20cell.md)`),
which Obsidian, GitHub and VS Code all follow; concept aliases (acronyms,
other spellings) are in the frontmatter, so Obsidian's link search finds them.
Note names are unique across the vault: a title shared by two documents, or by
a document and a concept, gets the document's hash prefix.

Every note ends with MARKER. Whatever the owner writes below it is kept on
every export; everything above it is regenerated. Files are rewritten only
when their content changes. A note whose title changed (a fuller article
title, a concept's new spelling, a change of case) is moved to its new name
first, found by the doc_id / concept_id in its frontmatter, so the owner's text
moves with it. Notes that are no longer generated (a removed document or
concept) are reported; --prune deletes those with nothing below the marker,
never one the owner wrote in or a file without the marker.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from studyapp.corpus.citations import cited_by, cites
from studyapp.index.review import tags_of
from studyapp.use.concepts import concept_doc_counts, concept_documents
from studyapp.use.display import display_title
from studyapp.vocab.define import _spellings, definitions_of
from studyapp.vocab.normalize import label_key

MARKER = "<!-- studyapp: write your own notes below this line; everything above it is regenerated -->"
FOLDER = {"book": "books", "article": "articles", "concept": "concepts"}
NAME_MAX = 120
DOC_CONCEPTS = 15          # inferred concepts listed on a document note (author keywords: all)
CONCEPT_DOCS = 25          # books and articles listed on a concept note, each
ABSTRACT_MAX = 3000
_UNSAFE_RE = re.compile(r'[\\/:*?"<>|#^\[\]{}%`\x00-\x1f]')
_WS_RE = re.compile(r"\s+")
_KEY_RE = re.compile(r'^(?:doc_id: "(?P<doc>[0-9a-f]{64})"|concept_id: (?P<concept>\d+))$', re.MULTILINE)
_MOVING = ".studyapp-moving"     # a note between its old and new name (see _follow_renames)
PdfDirs = dict[str, "Path | list[Path] | None"]
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


@dataclass
class ExportResult:
    notes: Counter = field(default_factory=Counter)      # folder -> notes generated
    written: int = 0
    unchanged: int = 0
    stale: list[Path] = field(default_factory=list)       # no longer generated, kept
    skipped: list[Path] = field(default_factory=list)     # an owner's file (no marker) has the note's name
    pruned: list[Path] = field(default_factory=list)
    renamed: list[tuple[Path, Path]] = field(default_factory=list)   # (old, new): the note's title changed


@dataclass
class _Doc:
    doc_id: str
    kind: str
    title: str
    doi: str | None
    isbn: str | None
    pages: int | None
    journal: str | None
    year: int | None
    abstract: str | None
    text_source: str
    source_path: str | None
    name: str = ""


@dataclass
class _Concept:
    concept_id: int
    label: str
    source: str
    aliases: list[str]
    name: str = ""


# --- names and links -------------------------------------------------------------

def safe_name(text: str) -> str:
    """A file name every OS and Obsidian accept: no path or link syntax, no
    trailing dots or spaces (Windows), not a reserved device name."""
    name = _WS_RE.sub(" ", _UNSAFE_RE.sub(" ", text)).strip()
    if len(name) > NAME_MAX:
        name = name[:NAME_MAX].rsplit(" ", 1)[0]
    name = name.rstrip(" .") or "untitled"
    if name.lower() in _WINDOWS_RESERVED:
        name += "_"
    return name


def _allocate(concepts: list[_Concept], docs: list[_Doc]) -> None:
    """Unique names, case-insensitively (Windows and macOS file systems)."""
    reserved = {"index"} | {f"{folder}-{k}".lower() for folder in FOLDER.values() for k in _LETTERS}
    by_name = Counter(safe_name(c.label).casefold() for c in concepts)
    taken: set[str] = set(reserved)
    for c in sorted(concepts, key=lambda c: c.concept_id):
        base = safe_name(c.label)
        name = base if by_name[base.casefold()] == 1 and base.casefold() not in taken else f"{base} (concept {c.concept_id})"
        c.name = name
        taken.add(name.casefold())
    doc_names = Counter(safe_name(d.title).casefold() for d in docs)
    for d in sorted(docs, key=lambda d: d.doc_id):
        base = safe_name(d.title)
        clash = doc_names[base.casefold()] > 1 or base.casefold() in taken
        d.name = f"{base} ({d.doc_id[:8]})" if clash else base
        taken.add(d.name.casefold())


def _link(text: str, folder: str, name: str, *, from_root: bool = False) -> str:
    target = f"{folder}/{quote(name)}.md" if from_root else f"../{folder}/{quote(name)}.md"
    return f"[{_escape(text)}]({target})"


def _escape(text: str) -> str:
    return text.replace("[", "\\[").replace("]", "\\]")


def _yaml(value) -> str:
    """JSON scalars and flow lists are valid YAML."""
    return json.dumps(value, ensure_ascii=False)


def _frontmatter(fields: dict) -> str:
    lines = ["---"] + [f"{k}: {_yaml(v)}" for k, v in fields.items() if v not in (None, [], "")] + ["---", ""]
    return "\n".join(lines)


# --- loading -------------------------------------------------------------------------

def _load_docs(conn: sqlite3.Connection, kinds: tuple[str, ...]) -> list[_Doc]:
    rows = conn.execute(
        f"SELECT d.doc_id, d.kind, d.title, d.doi, d.isbn, d.page_count, m.journal, m.year, m.abstract, "
        f"d.text_source, d.source_path "
        f"FROM documents d LEFT JOIN article_meta m USING (doc_id) "
        f"WHERE d.kind IN ({','.join('?' * len(kinds))}) ORDER BY d.doc_id", kinds).fetchall()
    return [_Doc(r[0], r[1], display_title(r[2], r[0]), *r[3:]) for r in rows]


def _load_concepts(conn: sqlite3.Connection) -> list[_Concept]:
    """Active concepts that some document is tagged with or that have a definition."""
    used = {c for (c,) in conn.execute("SELECT DISTINCT concept_id FROM doc_concepts")}
    used |= {c for (c,) in conn.execute("SELECT DISTINCT concept_id FROM concept_definitions")}
    used |= {c for (c,) in conn.execute("SELECT DISTINCT concept_id FROM tag_review WHERE verdict = 'accept'")}
    spelling = _spellings(conn)
    labels: dict[int, list[tuple[str, str]]] = {}
    for cid, label, kind in conn.execute("SELECT concept_id, label, kind FROM concept_labels ORDER BY freq DESC, label"):
        labels.setdefault(cid, []).append((label, kind))
    out = []
    for cid, pref, source in conn.execute(
            "SELECT concept_id, pref_label, source FROM concepts WHERE status = 'active' ORDER BY concept_id"):
        if cid not in used:
            continue
        shown = spelling.get(cid)
        if source == "wikipedia":
            shown = pref
        elif not shown or label_key(shown) != pref:
            shown = pref[:1].upper() + pref[1:]
        aliases = [(lab.upper() if kind == "acronym" else lab) for lab, kind in labels.get(cid, []) if kind != "pref"]
        aliases = [a for a in dict.fromkeys(aliases) if a.casefold() != shown.casefold()]
        out.append(_Concept(cid, shown, source, aliases))
    return out


# --- notes ------------------------------------------------------------------------------

def _pdf_path(dirs: Path | list[Path] | None, d: _Doc) -> Path | None:
    """The PDF in whichever folder holds it (book PDFs live in ../books or on the
    archive drive); the last folder when none does (a drive
    not connected), but None for a document that never had a PDF (V2 text)."""
    if dirs is None:
        return None
    dirs = [dirs] if isinstance(dirs, Path) else [x for x in dirs if x is not None]
    if not dirs:
        return None
    paths = [x.absolute() / f"{d.doc_id}.pdf" for x in dirs]
    return next((x for x in paths if x.is_file()), paths[-1] if d.text_source == "pdf" else None)


def _doc_note(conn: sqlite3.Connection, d: _Doc, concepts: dict[int, _Concept], docs: dict[str, _Doc],
              pdf_dirs: PdfDirs, related: list[str]) -> str:
    tags = tags_of(conn, d.doc_id)
    author = [t for t in tags if t.origin == "author" and t.concept_id in concepts]
    inferred = [t for t in tags if t.origin in ("inferred", "owner") and t.concept_id in concepts
                and (t.origin == "owner" or t.coverage is not None)][:DOC_CONCEPTS]
    out = [_frontmatter({
        "title": d.title, "doc_id": d.doc_id, "kind": d.kind, "doi": d.doi, "isbn": d.isbn,
        "journal": d.journal, "year": d.year, "pages": d.pages, "tags": [d.kind],
        "concepts": [concepts[t.concept_id].label for t in author + inferred],
    }), f"# {d.title}", ""]

    facts = ["Book" if d.kind == "book" else "Article"]
    facts += [str(x) for x in (d.journal, d.year) if x]
    if d.pages:
        facts.append(f"{d.pages} pages")
    if d.doi:
        facts.append(f"[doi:{d.doi}](https://doi.org/{quote(d.doi, safe='/:;()')})")
    # by the folder it was added to, not its kind: articles/ holds some books, books/ some papers
    added_as = {"articles": "article", "books": "book"}.get((d.source_path or "").split("/")[0], d.kind)
    pdf = _pdf_path(pdf_dirs.get(added_as), d)
    if pdf is not None:
        facts.append(f"[PDF]({pdf.as_uri()})")
    elif d.text_source != "pdf":
        facts.append("text only, no PDF")
    out += [" · ".join(facts), ""]

    if d.abstract:
        text = _WS_RE.sub(" ", d.abstract).strip()
        out += ["## Abstract", "", text[:ABSTRACT_MAX] + ("…" if len(text) > ABSTRACT_MAX else ""), ""]
    if author:
        out += ["## Author keywords", ""]
        out += [f"- {_link(concepts[t.concept_id].label, 'concepts', concepts[t.concept_id].name)}" for t in author]
        out.append("")
    if inferred:
        out += ["## Concepts", ""]
        for t in inferred:
            where = f" (from p. {t.first_page})" if t.first_page else ""
            mark = " (accepted)" if t.verdict == "accept" else ""
            out.append(f"- {_link(concepts[t.concept_id].label, 'concepts', concepts[t.concept_id].name)}{where}{mark}")
        out.append("")
    for heading, links in (("Cites (in your library)", cites(conn, d.doc_id)),
                           ("Cited by (in your library)", cited_by(conn, d.doc_id))):
        shown = [docs[x] for x in dict.fromkeys(x.doc_id for x in links) if x in docs]
        if shown:
            out += [f"## {heading}", ""]
            out += [f"- {_link(o.title, FOLDER[o.kind], o.name)}" for o in shown]
            out.append("")
    rel = [docs[r] for r in related if r in docs]
    if rel:
        out += ["Related: " + ", ".join(_link(o.title, FOLDER[o.kind], o.name) for o in rel), ""]
    return "\n".join(out)


def _concept_note(conn: sqlite3.Connection, c: _Concept, concepts: dict[int, _Concept], docs: dict[str, _Doc],
                  counts: tuple[int, int]) -> str:
    out = [_frontmatter({"title": c.label, "aliases": c.aliases, "concept_id": c.concept_id,
                         "source": c.source, "tags": ["concept"]}), f"# {c.label}", ""]
    defs = definitions_of(conn, c.concept_id)
    for i, f in enumerate(defs):
        if f.source_kind == "mined" and f.doc_id in docs:
            src = docs[f.doc_id]
            where = _link(src.title, FOLDER[src.kind], src.name) + (f", p. {f.page_no}" if f.page_no else "")
        elif f.source_kind == "wikipedia":
            where = f"[Wikipedia]({f.url})" if f.url else "Wikipedia"
        elif f.source_kind == "manual":
            where = "your definition"
        else:
            where = f.source_kind
        text = _WS_RE.sub(" ", f.text).strip()
        if i == 0:
            out += [f"> {text}", f"> — {where}", ""]
        else:
            if i == 1:
                out += ["Other definitions:", ""]
            out.append(f"- {text} — {where}")
    if len(defs) > 1:
        out.append("")

    def rel(sql: str) -> list[str]:
        return [_link(concepts[x].label, "concepts", concepts[x].name)
                for (x,) in conn.execute(sql, (c.concept_id,)) if x in concepts]
    broader = rel("SELECT dst FROM concept_relations WHERE src = ? AND rel = 'broader'")
    narrower = rel("SELECT r.src FROM concept_relations r JOIN concepts k ON k.concept_id = r.src "
                   "WHERE r.dst = ? AND r.rel = 'broader' ORDER BY k.support DESC")
    related = rel("SELECT dst FROM concept_relations WHERE src = ? AND rel = 'related' ORDER BY weight DESC")
    if broader:
        out.append("Broader: " + ", ".join(broader))
    if narrower:
        out.append("Narrower: " + ", ".join(narrower))
    if broader or narrower:
        out.append("")

    books, articles = counts
    out += [f"{books:,} book(s) and {articles:,} article(s) are tagged with it.", ""]
    for kind, heading in (("book", "Books"), ("article", "Articles")):
        listed = [x for x in concept_documents(conn, c.concept_id, kind, CONCEPT_DOCS) if x.doc_id in docs]
        if not listed:
            continue
        out += [f"## {heading}", ""]
        for x in listed:
            o = docs[x.doc_id]
            notes = []
            if x.first_page:
                notes.append(f"from p. {x.first_page}")
            if x.origin == "author":
                notes.append("author keyword")
            if x.via_narrower:
                notes.append("via a narrower concept")
            out.append(f"- {_link(o.title, FOLDER[o.kind], o.name)}" + (f" ({', '.join(notes)})" if notes else ""))
        out.append("")
    if related:
        out += ["Related: " + ", ".join(related), ""]
    return "\n".join(out)


# --- indexes ----------------------------------------------------------------------------

_LETTERS = [chr(c) for c in range(ord("A"), ord("Z") + 1)] + ["0-9", "other"]


def _letter(name: str) -> str:
    ch = name[:1].upper()
    if "A" <= ch <= "Z":
        return ch
    return "0-9" if ch.isdigit() else "other"


def _index_pages(folder: str, items: list[tuple[str, str]], noun: str) -> dict[str, str]:
    """{file: content} for a folder: INDEX.md and one page per first letter.
    items: (note name, line suffix)."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for name, suffix in sorted(items, key=lambda x: x[0].casefold()):
        groups.setdefault(_letter(name), []).append((name, suffix))
    pages = {}
    lines = [f"# {folder.capitalize()}", "", f"{len(items):,} {noun}, by first letter. Generated by `studyapp export`.", ""]
    for key in _LETTERS:
        if key not in groups:
            continue
        page = f"{folder}-{key}"
        lines.append(f"- [{key}]({quote(page)}.md): {len(groups[key]):,} {noun}")
        body = [f"# {folder.capitalize()}: {key}", "", "Up: [index](INDEX.md)", ""]
        body += [f"- [{_escape(name)}]({quote(name)}.md){suffix}" for name, suffix in groups[key]]
        pages[f"{page}.md"] = "\n".join(body) + "\n"
    pages["INDEX.md"] = "\n".join(lines) + "\n"
    return pages


# --- export -------------------------------------------------------------------------------

def _owner_tail(path: Path) -> str | None:
    """What follows MARKER in an existing note; None if the file has no marker."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "\n"
    i = text.find(MARKER)
    return None if i < 0 else text[i + len(MARKER):]


def _note_key(path: Path) -> tuple[str, str] | None:
    """("doc", doc_id) or ("concept", id) from a note's frontmatter."""
    try:
        with path.open(encoding="utf-8") as f:
            head = f.read(4096).lstrip("﻿").replace("\r\n", "\n")   # an editor may add either
    except (OSError, UnicodeDecodeError):
        return None
    if not head.startswith("---\n"):
        return None
    end = head.find("\n---\n", 3)
    m = _KEY_RE.search(head, 0, end if end > 0 else len(head))
    if not m:
        return None
    return ("doc", m["doc"]) if m["doc"] else ("concept", m["concept"])


def _follow_renames(out_dir: Path, wanted: dict[tuple[str, str], Path], result: ExportResult) -> None:
    """Move each generated note whose name changed to its new name, owner text and all.

    Notes are found by the key in their frontmatter. File names are compared
    exactly, so a change of case is a rename too (case-insensitive file
    systems keep the old case when a file is merely rewritten, and the links,
    which use the new case, then break on GitHub and Linux). Two phases, old
    name -> temporary -> new name, so names can be swapped and a case-only
    rename works on Windows. A note whose new name is taken by an owner's file,
    or by another note with owner text, stays where it is (and shows as stale)."""
    found: dict[tuple[str, str], list[Path]] = {}
    for folder in FOLDER.values():
        d = out_dir / folder
        for path in sorted([*d.glob("*.md"), *d.glob(f"*{_MOVING}")]):   # also a run stopped mid-move
            key = _note_key(path)
            if key is not None:
                found.setdefault(key, []).append(path)
    moves: list[tuple[tuple[str, str], Path | None, Path, Path]] = []     # (key, old name, temporary, new name)
    for key, paths in found.items():
        target = wanted.get(key)
        if target is None or any(p.parent == target.parent and p.name == target.name for p in paths):
            continue
        old = paths[0]
        if _owner_tail(old) is None:                 # no marker: not a note this program wrote
            continue
        if old.name.endswith(_MOVING):               # left by a stopped run
            moves.append((key, None, old, target))
            continue
        tmp = old.with_name(f".{key[0]}-{key[1][:16]}{_MOVING}")
        os.replace(old, tmp)
        moves.append((key, old, tmp, target))
    for key, old, tmp, target in moves:
        if target.exists():                          # case-insensitively, on Windows and macOS
            tail = _owner_tail(target)
            if tail is None or tail.strip():         # never overwrite someone's text: leave this note be
                back = old if old is not None and not old.exists() \
                    else target.with_name(f"{target.stem} ({key[1][:8]}).md")
                os.replace(tmp, back)
                continue
            target.unlink()                          # a generated note with nothing of the owner's
        os.replace(tmp, target)
        result.renamed.append((old or tmp, target))


def _write(path: Path, content: str, result: ExportResult) -> None:
    try:
        if path.read_text(encoding="utf-8") == content:
            result.unchanged += 1
            return
    except FileNotFoundError:
        pass
    path.write_text(content, encoding="utf-8", newline="\n")
    result.written += 1


def export_vault(conn: sqlite3.Connection, out_dir: Path, *, pdf_dirs: PdfDirs | None = None,
                 kinds: tuple[str, ...] = ("book", "article"), related=None, prune: bool = False,
                 progress=None) -> ExportResult:
    """`related(doc_id) -> [doc_id, ...]`, optional, fills each document's Related line.
    pdf_dirs: "article" / "book" (the folder a PDF was added to) -> folder, or
    folders to look in for the PDF, in order."""
    result = ExportResult()
    pdf_dirs = pdf_dirs or {}
    concepts_list = _load_concepts(conn)
    docs_list = _load_docs(conn, kinds)
    _allocate(concepts_list, docs_list)
    concepts = {c.concept_id: c for c in concepts_list}
    docs = {d.doc_id: d for d in docs_list}
    counts = concept_doc_counts(conn)

    for folder in FOLDER.values():
        (out_dir / folder).mkdir(parents=True, exist_ok=True)
    obsidian = out_dir / ".obsidian"
    if not obsidian.exists():                     # the owner's settings, once made, are theirs
        obsidian.mkdir()
        (obsidian / "app.json").write_text(json.dumps(
            {"useMarkdownLinks": True, "newLinkFormat": "relative", "alwaysUpdateLinks": True}, indent=2),
            encoding="utf-8")

    wanted = {("concept", str(c.concept_id)): out_dir / "concepts" / f"{c.name}.md" for c in concepts_list}
    wanted.update({("doc", d.doc_id): out_dir / FOLDER[d.kind] / f"{d.name}.md" for d in docs_list})
    _follow_renames(out_dir, wanted, result)

    generated: set[Path] = set()
    total = len(concepts_list) + len(docs_list)
    done = 0

    def emit(path: Path, body: str) -> None:
        nonlocal done
        tail = _owner_tail(path)
        content = body.rstrip("\n") + "\n\n" + MARKER + (tail if tail is not None else "\n")
        if tail is None:                          # an owner's file of the same name: never overwrite it
            result.skipped.append(path)
        else:
            _write(path, content, result)
        generated.add(path)
        done += 1
        if progress and (done % 500 == 0 or done == total):
            progress(done, total)

    for c in concepts_list:
        emit(out_dir / "concepts" / f"{c.name}.md", _concept_note(conn, c, concepts, docs, counts.get(c.concept_id, (0, 0))))
        result.notes["concepts"] += 1
    for d in docs_list:
        rel = related(d.doc_id) if related else []
        emit(out_dir / FOLDER[d.kind] / f"{d.name}.md", _doc_note(conn, d, concepts, docs, pdf_dirs, rel))
        result.notes[FOLDER[d.kind]] += 1

    # indexes (wholly generated: no owner part)
    concept_items = [(c.name, f" ({counts.get(c.concept_id, (0, 0))[0]} books, {counts.get(c.concept_id, (0, 0))[1]} articles)")
                     for c in concepts_list]
    sections = [("concepts", concept_items, "concepts")]
    for kind in kinds:
        sections.append((FOLDER[kind], [(d.name, "") for d in docs_list if d.kind == kind], FOLDER[kind]))
    for folder, items, noun in sections:
        for file, content in _index_pages(folder, items, noun).items():
            path = out_dir / folder / file
            _write(path, content, result)
            generated.add(path)
    root = ["# Library", "", "Generated by `studyapp export`; notes keep what you write below their marker line.", ""]
    root.append(f"- [Concepts](concepts/INDEX.md): {result.notes['concepts']:,} concepts, each with its definition, "
                "related concepts and the books and articles about it. Start here.")
    for kind in kinds:
        root.append(f"- [{FOLDER[kind].capitalize()}]({FOLDER[kind]}/INDEX.md): {result.notes[FOLDER[kind]]:,} notes")
    if (out_dir / "prompts" / "results" / "INDEX.md").exists():      # `studyapp prompts` (use/export_prompts.py)
        root.append("- [Reading lists](prompts/results/INDEX.md): one per prompt in `prompts/prompts/`, ranked by `studyapp prompts`")
    _write(out_dir / "INDEX.md", "\n".join(root) + "\n", result)

    for folder in FOLDER.values():
        for path in sorted((out_dir / folder).glob("*.md")):
            if path in generated or path in result.skipped:
                continue
            tail = _owner_tail(path)
            if prune and tail is not None and not tail.strip():
                path.unlink()
                result.pruned.append(path)
            else:
                result.stale.append(path)
    return result
