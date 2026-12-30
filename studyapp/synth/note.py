"""Stages 7 and 9: the vault note, and the owner's ticks read back from it.

The note is composed by selection only: every sentence in quotation marks is a
document's own, with its title and page. Each quote and idea is a checkbox:
`[x]` keep it in later runs, `[-]` never show it again (listed under Dropped,
where clearing the mark brings it back). A line carries its identity in an HTML
comment, so ticks survive moved or edited lines. Text below MARKER is the owner's.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote as url

from studyapp.synth.claims import Claim
from studyapp.synth.pipeline import Synthesis
from studyapp.use.display import display_title
from studyapp.use.export_obsidian import FOLDER, MARKER, _allocate, _escape, _load_concepts, _load_docs, safe_name
from studyapp.use.export_reports import ReportResult, _cell, _put

GLANCE = 20                 # papers in the table
VERDICT = {"x": "keep", "X": "keep", "-": "drop", " ": None}
MARK = {"keep": "x", "drop": "-", None: " "}
_LINE_RE = re.compile(r"^- \[(.)\] .*<!--(q|i):([0-9a-f]+(?:-\d+)?)-->\s*$")
_IDEA_RE = re.compile(r"^(\d+)-(\d+)$")


def note_path(vault: Path, text: str, about: str | None) -> Path:
    name = f"{about[:1].upper() + about[1:]} - {text}" if about else text
    return vault / "syntheses" / "evidence" / f"{safe_name(name.rstrip('?. '))}.md"


def read_ticks(path: Path, key: str) -> tuple[dict[str, str | None], dict[tuple[int, int], str | None]]:
    """(quote hash -> verdict, idea -> verdict) from this question's note; empty when
    there is none. A mark this program doesn't know is left as it is."""
    try:
        text = path.read_text(encoding="utf-8").lstrip("\ufeff").replace("\r\n", "\n")
    except FileNotFoundError:
        return {}, {}
    head = text.split(MARKER, 1)[0]
    if MARKER not in text or f'question_key: "{key}"' not in head:
        return {}, {}
    quotes: dict[str, str | None] = {}
    pairs: dict[tuple[int, int], str | None] = {}
    for line in head.splitlines():
        m = _LINE_RE.match(line)
        if not m or m[1] not in VERDICT:
            continue
        verdict = VERDICT[m[1]]
        if m[2] == "q":
            quotes[m[3]] = verdict or quotes.get(m[3])          # one quote on two lines: any tick counts
        elif idea := _IDEA_RE.match(m[3]):
            pairs[(int(idea[1]), int(idea[2]))] = verdict
    return quotes, pairs


def save_ticks(conn: sqlite3.Connection, key: str, quotes: dict[str, str | None], pairs: dict[tuple[int, int], str | None]) -> int:
    """Store the ticks (owner data); returns how many changed. A quote's words come
    from the run that showed it; a line whose quote is unknown is ignored."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    known = {h: (d, t) for h, d, t in conn.execute("SELECT quote_hash, doc_id, text FROM synth_claims WHERE question_key = ?", (key,))}
    before = conn.total_changes
    with conn:
        for h, v in quotes.items():
            if v is None:
                conn.execute("DELETE FROM synth_judgments WHERE question_key = ? AND quote_hash = ?", (key, h))
            elif conn.execute("UPDATE synth_judgments SET verdict = ?, at = ? WHERE question_key = ? AND quote_hash = ? AND verdict != ?",
                              (v, now, key, h, v)).rowcount == 0 and h in known:
                conn.execute("INSERT OR IGNORE INTO synth_judgments VALUES (?, ?, ?, ?, ?, ?)", (key, h, *known[h], v, now))
        for (a, b), v in pairs.items():
            if v is None:
                conn.execute("DELETE FROM idea_review WHERE a = ? AND b = ?", (a, b))
            elif a < b:
                conn.execute("INSERT INTO idea_review VALUES (?, ?, ?, ?) ON CONFLICT(a, b) DO UPDATE SET verdict = excluded.verdict, "
                             "at = excluded.at WHERE verdict != excluded.verdict", (a, b, v, now))
    return conn.total_changes - before


def write_note(conn: sqlite3.Connection, s: Synthesis, vault: Path) -> tuple[Path, str]:
    """(path, "written" | "unchanged" | "skipped": a file of the owner's holds that name)."""
    concepts_list, docs_list = _load_concepts(conn), _load_docs(conn, ("book", "article"))
    _allocate(concepts_list, docs_list)
    notes = {c.concept_id: (c.label, c.name) for c in concepts_list}
    docs = {d.doc_id: d for d in docs_list}
    labels = dict(conn.execute("SELECT concept_id, pref_label FROM concepts"))

    def concept(cid: int) -> str:
        if cid not in notes:
            return _escape(labels.get(cid, str(cid)))
        return f"[{_escape(notes[cid][0])}](../../concepts/{url(notes[cid][1])}.md)"

    def source(doc_id: str) -> str:
        d = docs.get(doc_id)
        if d is None:
            return doc_id[:12]
        return f"[{_escape(display_title(d.title, doc_id))}](../../{FOLDER[d.kind]}/{url(d.name)}.md)"

    def cite(c: Claim) -> str:
        d = docs.get(c.doc_id)
        bits = [source(c.doc_id)] + [_escape(str(x)) for x in ((d.journal, d.year) if d else ()) if x]
        return ", ".join(bits + ([f"p. {c.page}"] if c.page is not None else []))

    def line(c: Claim) -> str:
        return f'- [{"x" if c.kept else " "}] "{_escape(c.text)}" — {cite(c)} <!--q:{c.hash}-->'

    used = {c.doc_id for c in s.claims}
    years = sorted(docs[d].year for d in used if d in docs and docs[d].year)
    q = s.question
    lines = [f"# {_escape(q.text)}", "",
             "Generated by `studyapp synth`: every sentence in quotation marks is the document's own text, from the page given. "
             "Tick `[x]` to keep a quote in later runs, `[-]` to drop it for good. Write your synthesis below the last line.", "",
             "- **Read as:** " + "; ".join(f"{_escape(x.text)} ({x.why})" for x in q.subqueries)]
    if q.concepts:
        lines.append("- **Concepts:** " + ", ".join(concept(c) for c, _ in q.concepts))
    lines.append(f"- **Evidence:** {len(s.claims)} claims from {len(used)} documents, of {len(s.evidence.docs)} read")
    if years:
        recent = Counter(y if y >= years[-1] - 3 else 0 for y in years)
        lines.append("- **Published:** " + " · ".join(f"{y}: {recent[y]}" for y in sorted((y for y in recent if y), reverse=True))
                     + (f" · earlier: {recent[0]}" if recent[0] else ""))
    lines.append("")

    if not s.claims:
        lines += ["No sentence in the library answers this. Try other words with `--also`, or name the topic with `--about`.", ""]

    best: dict[str, Claim] = {}
    for c in sorted(s.claims, key=lambda c: (not c.kept, not c.finding, -c.score)):
        if c.kind == "article":
            best.setdefault(c.doc_id, c)
    rows = sorted((c for c in best.values() if c.finding), key=lambda c: (not c.kept, -c.score))[:GLANCE]
    if rows:
        settings = _settings(conn, [c.doc_id for c in rows], {c for c, _ in q.concepts})
        lines += ["## At a glance", "", "| Paper | Year | Setting | Finding |", "|---|---|---|---|"]
        for c in rows:
            d = docs.get(c.doc_id)
            page = f" (p. {c.page})" if c.page is not None else ""
            lines.append(f"| {source(c.doc_id).replace('|', chr(92) + '|')} | {d.year if d and d.year else ''} | "
                         f"{_cell(settings.get(c.doc_id, ''))} | \"{_cell(c.text)}\"{page} |")
        lines.append("")
    for t in s.themes:
        if t.shown:
            lines += [f"## Theme: {_escape(t.label)}", ""] + [line(c) for c in t.shown]
            if len(t.claims) > len(t.shown):
                lines.append(f"- … {len(t.claims) - len(t.shown)} more claims")
            lines.append("")

    conflicts, agree = ([r for r in s.relations if r.kind == k] for k in ("conflict", "agree"))
    if s.contrasts:
        lines += ["## Trade-offs and contrasts the authors state", ""] + [line(c) for c in s.contrasts] + [""]
    for title, why, rel in (("Possible conflicts", "Leads, not findings: check that both speak of the same system.", conflicts),
                            ("May say the same", "Each sentence follows from the other, by the entailment model; about half hold up.", agree)):
        if rel:
            lines += [f"## {title}", "", why, ""]
            for r in rel:
                lines += [f"- {_escape(r.why)}", f'  - "{_escape(r.a.text)}" — {cite(r.a)}', f'  - "{_escape(r.b.text)}" — {cite(r.b)}']
            lines.append("")
    if s.gaps and s.claims:
        lines += ["## Gaps", "", "Parts of the question that few of these claims speak of: a gap in the library, or in the wording.", ""]
        lines += [f"- **{_escape(g.what)}**: {g.documents or 'no'} document{'s' if g.documents != 1 else ''}" for g in s.gaps] + [""]
    if s.ideas:
        lines += ["## Ideas to check", "",
                  "Two concepts your articles never pair as keywords, joined by ones they share. A lead to judge, not a finding: "
                  "most won't hold.", ""]
        for i in s.ideas:
            a, b = sorted((i.a, i.c))
            seen = f"{i.together} passage{'s' if i.together != 1 else ''} name both" if i.together else "no passage names both"
            lines.append(f"- [{MARK[i.verdict]}] **{concept(i.a)} ~ {concept(i.c)}** via "
                         f"{', '.join(concept(x) for x, _ in i.bridges)} · {seen} <!--i:{a}-{b}-->")
            for bridge, x, y in i.quotes:
                lines += [f"  - {concept(bridge)}: \"{_escape(x.text)}\" — {cite(x)}", f'    - "{_escape(y.text)}" — {cite(y)}']
        lines.append("")
    if s.dropped or s.dropped_ideas:
        lines += ["## Dropped", "", "Clear a mark to bring it back.", ""]
        lines += [f'- [-] "{_escape(t)}" — {source(d)} <!--q:{h}-->' for h, d, t in s.dropped]
        lines += [f"- [-] {concept(a)} ~ {concept(b)} <!--i:{a}-{b}-->" for a, b in s.dropped_ideas] + [""]

    path = note_path(vault, q.text, q.about)
    path.parent.mkdir(parents=True, exist_ok=True)
    result = ReportResult()
    _put(path, {"report": "synthesis-evidence", "question_key": s.key, "question": q.text, "about": q.about, "also": s.also},
         "\n".join(lines), result)
    return path, "skipped" if result.skipped else "written" if result.written else "unchanged"


def _settings(conn: sqlite3.Connection, doc_ids: list[str], skip: set[int]) -> dict[str, str]:
    """Each article's most specific other author keyword that at least two articles share."""
    out: dict[str, str] = {}
    for d, cid, label in conn.execute(
            f"SELECT k.doc_id, k.concept_id, c.pref_label FROM doc_keywords k JOIN concepts c USING (concept_id) "
            f"WHERE k.doc_id IN ({','.join('?' * len(doc_ids))}) AND c.status = 'active' AND c.support >= 2 "
            f"ORDER BY c.support, c.pref_label", doc_ids):
        if cid not in skip:
            out.setdefault(d, label)
    return out
