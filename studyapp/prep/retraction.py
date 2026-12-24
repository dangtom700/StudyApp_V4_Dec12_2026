"""Keep retracted papers out of the library (`add` step 1, `studyapp retracted`).

Retracted = Crossref lists an update of type retraction, withdrawal or removal
for the DOI (corpus/crossref.py), or the file is a retraction notice. Errata,
corrections and expressions of concern don't count.

Two passes, before dedupe, so every later stage of the run sees the library
without them:

  1. library purge: documents already in the library that are retracted are
     removed (rows, file names and PDF), with their names and DOI recorded in
     `retractions` first.
  2. incoming screen: a new download that is retracted is deleted the same way
     (as dedupe deletes a duplicate) and never reaches `documents`.

Signals, cheapest first:
  known     the download name or the bytes (sha256) were kept out before
  name      a download name starts with RETRACTED / WITHDRAWN / Retraction notice /
            Withdrawal notice
  title     so does the title (documents.title, or an incoming PDF's metadata title)
  stamp     page 1 opens with "Retraction notice", "Withdrawal notice" or "RETRACTED", or a line of
            page 1-2 is exactly RETRACTED (Elsevier's watermark). Case matters:
            "the plunger is at a retracted position" is not a stamp.
  crossref  Crossref flags the DOI. For a library document, or an incoming file,
            only when its title agrees with Crossref's title for that DOI: the
            DOI is the first one on page 1, which is now and then another paper's,
            and a wrong one must not delete a good PDF for good.

Page stamps are read once per document text (stage_state 'retraction'). Each DOI
is asked once; a library DOI is asked again after RECHECK_DAYS (at most
RECHECK_MAX a run) to catch retractions published after the download. Offline,
nothing is asked and the cache is used.

The owner's rows that name a removed document (tag_review, user_meta,
prompt_judgments, doc_doi) have no foreign key and are left: its doc_id is never
reused, as the file's bytes are refused from then on, so they stay inert.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from studyapp.config import Paths
from studyapp.corpus import crossref
from studyapp.ingest.identity import download_title, find_article_doi
from studyapp.ingest.pdf import clean_page
from studyapp.prep.common import incoming_pdfs, now, sha256_file

STAGE = "retraction"
RECHECK_DAYS = 90
RECHECK_MAX = 2000
HEAD_CHARS = 300            # how far into page 1 a notice's heading may sit (after the journal line)
TITLE_AGREE = 0.8           # share of our title's words that Crossref's title must contain

# Names and titles: the publishers' prefixes. RETRACTED / RETRACTION / WITHDRAWN only in
# capitals (a book may be called "Withdrawn ..."), "Retraction notice/note" in any case.
_NAME_RE = re.compile(r"^\s*(?:RETRACTED\b|RETRACTION\b|WITHDRAWN\b|(?i:(?:retraction|withdrawal)[\s_:-]+not(?:e|ice)\b))")
_HEAD_RE = re.compile(r"^\s*(?:(?i:(?:retraction|withdrawal)[\s:-]+not(?:e|ice)\b)|RETRACTED\b)", re.M)
_WATERMARK_RE = re.compile(r"^\s*RETRACTED\s*$", re.M)
_PREFIX_RE = re.compile(r"^\s*(?:retracted(?: article)?|withdrawn|withdrawal[\s_-]+notice(?:[\s_-]+to)?|retraction(?:[\s_-]+notice|[\s_-]+note)?"
                        r"(?:[\s_-]+to)?)\b[\s:_\-\u2013\u2014\"'\u201c\u201d]*", re.I)
_WORD_RE = re.compile(r"[0-9a-z]+")


def offline_signal(names=(), titles=(), pages=()) -> str | None:
    """'name', 'title' or 'stamp' when a download name, a title or the first pages
    say the paper is retracted (or is a retraction notice), else None."""
    if any(n and _NAME_RE.match(n) for n in names):
        return "name"
    if any(t and _NAME_RE.match(t) for t in titles):
        return "title"
    pages = list(pages)[:2]
    if pages and _HEAD_RE.search(pages[0][:HEAD_CHARS]):
        return "stamp"
    if any(_WATERMARK_RE.search(p) for p in pages):
        return "stamp"
    return None


def _words(title: str) -> list[str]:
    stem = title[:-4] if title.lower().endswith(".pdf") else title
    part = download_title(stem)
    cut = part is not None                  # a ScienceDirect name: the title part, cut mid-word
    text = _PREFIX_RE.sub("", (part if cut else stem).replace("-", " ").replace("_", " "))
    words = _WORD_RE.findall(text.lower())
    return words[:-1] if cut and len(words) > 3 else words


def titles_agree(ours, theirs: str | None) -> bool:
    """Does one of our titles (or download names) name the work Crossref calls `theirs`?"""
    if not theirs:
        return False
    their = set(_words(theirs))
    for t in ours:
        mine = set(_words(t)) if t else set()
        if len(mine) >= 3 and len(mine & their) / len(mine) >= TITLE_AGREE:
            return True
    return False


# --- the Crossref part ---------------------------------------------------------

@dataclass
class Asked:
    asked: int = 0
    requests: int = 0
    failed: int = 0


def _ask(conn, dois: list[str], api, asked: Asked, progress=None) -> None:
    if not dois or api is None:
        return
    r = crossref.check_retractions(conn, dois, api, progress=progress)
    asked.asked += r.asked
    asked.requests += r.requests
    asked.failed += r.failed


def due(conn: sqlite3.Connection, dois: list[str], *, recheck: bool, force: bool = False,
        today: datetime | None = None) -> list[str]:
    """Which of `dois` to ask Crossref: never asked; with `recheck`, also those last
    asked more than RECHECK_DAYS ago (oldest first, RECHECK_MAX at most); with
    `force`, all."""
    wanted = list(dict.fromkeys(d.lower() for d in dois if d))
    if force:
        return wanted
    cached = crossref.checks(conn, wanted)
    out = [d for d in wanted if d not in cached]
    if recheck:
        cutoff = ((today or datetime.now(timezone.utc)) - timedelta(days=RECHECK_DAYS)).isoformat(timespec="seconds")
        old = sorted((c.checked_at, d) for d, c in cached.items() if c.checked_at < cutoff)
        out += [d for _, d in old[:RECHECK_MAX]]
    return out


# --- removing and refusing -----------------------------------------------------

@dataclass
class Removed:
    doc_id: str
    title: str | None
    doi: str | None
    reason: str
    action: str             # removed | would-remove | refused | would-refuse
    name: str | None = None
    file_missing: bool = False


def _record(conn, doc_id, names, doi, corpus, reason, action) -> None:
    at = now()
    conn.executemany("INSERT INTO retractions(at, doc_id, name, doi, corpus, reason, action) VALUES (?,?,?,?,?,?,?)",
                     [(at, doc_id, n, (doi or "").lower() or None, corpus, reason, action) for n in (names or [None])])


def _pdf_paths(paths: Paths, source_path: str | None, doc_id: str) -> list[Path]:
    """Where the document's PDF may be: its source_path, and for a book the archive too."""
    out = [paths.root / source_path] if source_path else []
    if source_path and source_path.startswith("books/") and paths.book_archive_dir is not None:
        out.append(paths.book_archive_dir / f"{doc_id}.pdf")
    return out


def remove_document(conn: sqlite3.Connection, paths: Paths, doc_id: str, reason: str) -> Removed:
    """Take a document out of the library: record it, delete its PDF and its rows."""
    kind, title, doi, source_path = conn.execute(
        "SELECT kind, title, doi, source_path FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    corpus = "books" if (source_path or "").startswith("books/") or (not source_path and kind == "book") else "articles"
    names = [n for (n,) in conn.execute("SELECT name FROM file_names WHERE doc_id = ? ORDER BY source, seq", (doc_id,))]
    # Recorded first: once the file is gone, the record is what refuses it again.
    _record(conn, doc_id, names, doi, corpus, reason, "removed")
    conn.commit()
    found = False
    for p in _pdf_paths(paths, source_path, doc_id):
        if p.is_file():
            p.unlink()
            found = True
    conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM file_names WHERE doc_id = ?", (doc_id,))
    conn.commit()
    return Removed(doc_id, title, doi, reason, "removed", names[0] if names else None, file_missing=not found)


def is_refused(conn: sqlite3.Connection, *, doc_id: str | None = None, name: str | None = None) -> bool:
    """Was this file (bytes or download name) kept out before? Not by DOI alone: a
    notice may carry a DOI cut by extraction (`10.1016/j.rser.20`), which another
    paper's page 1 can yield too. A retracted DOI is refused through Crossref's
    cached answer instead (the crossref signal), which works offline once asked."""
    q = lambda sql, v: v and conn.execute(sql, (v,)).fetchone() is not None    # noqa: E731
    return bool(q("SELECT 1 FROM retractions WHERE doc_id = ?", doc_id)
                or q("SELECT 1 FROM retractions WHERE name = ?", name))


# --- 1. the library ------------------------------------------------------------

@dataclass
class PurgeResult:
    removed: list[Removed] = field(default_factory=list)
    disagree: list[tuple[str, str | None, str, str | None]] = field(default_factory=list)  # (doc_id, title, doi, crossref title)
    scanned: int = 0                 # documents whose first pages were read for a stamp
    asked: Asked = field(default_factory=Asked)


def _stamped(conn: sqlite3.Connection, force: bool) -> tuple[dict[str, str], list[tuple[str, str]], int]:
    """({doc_id: 'stamp'} for documents whose first pages carry a stamp, the
    (doc_id, text hash) pairs read, how many were read). Only documents not
    read since their text last changed (stage_state 'retraction')."""
    rows = conn.execute(
        "SELECT d.doc_id, t.text_sha256, s.text_sha256 FROM documents d "
        "JOIN doc_text t USING (doc_id) "
        "LEFT JOIN stage_state s ON s.doc_id = d.doc_id AND s.stage = ?", (STAGE,)).fetchall()
    hits: dict[str, str] = {}
    done: list[tuple[str, str]] = []
    for doc_id, sha, seen in rows:
        if not force and sha == seen:
            continue
        pages = [t for (t,) in conn.execute(
            "SELECT text FROM pages WHERE doc_id = ? AND page_no IN (1, 2) ORDER BY page_no", (doc_id,))]
        if offline_signal(pages=pages):
            hits[doc_id] = "stamp"
        done.append((doc_id, sha))
    return hits, done, len(done)


def purge_library(conn: sqlite3.Connection, paths: Paths, api=None, *, dry_run: bool = False,
                  force: bool = False, progress=None) -> PurgeResult:
    """Remove the library's retracted documents. `api` None: offline (cache only)."""
    result = PurgeResult()
    docs = {d: (t, doi) for d, t, doi in conn.execute("SELECT doc_id, title, doi FROM documents")}
    names: dict[str, list[str]] = {}
    for d, n in conn.execute("SELECT doc_id, name FROM file_names ORDER BY doc_id, seq"):
        names.setdefault(d, []).append(n)

    hits: dict[str, str] = {}
    for d in docs:
        if is_refused(conn, doc_id=d):
            hits[d] = "known"
    for d, (title, _) in docs.items():
        reason = offline_signal(names=names.get(d, ()), titles=(title,))
        if reason:
            hits.setdefault(d, reason)
    stamped, read, result.scanned = _stamped(conn, force)
    for d, reason in stamped.items():
        hits.setdefault(d, reason)

    by_doi: dict[str, list[str]] = {}
    for d, (_, doi) in docs.items():
        if doi:
            by_doi.setdefault(doi.lower(), []).append(d)
    _ask(conn, due(conn, list(by_doi), recheck=True, force=force), api, result.asked, progress)
    for doi, check in crossref.checks(conn, list(by_doi)).items():
        if not check.retracted:
            continue
        for d in by_doi[doi]:
            if d in hits:
                continue
            title = docs[d][0]
            if titles_agree([title, *names.get(d, [])], check.title):
                hits[d] = "crossref"
            else:
                result.disagree.append((d, title, doi, check.title))

    if not dry_run:
        # Pages read: not read again until the text changes. Written before the removals,
        # whose cascade drops the rows of the documents removed.
        conn.executemany("INSERT INTO stage_state(doc_id, stage, text_sha256) VALUES (?,?,?) "
                         "ON CONFLICT(doc_id, stage) DO UPDATE SET text_sha256 = excluded.text_sha256",
                         [(d, STAGE, sha) for d, sha in read])
        conn.commit()
    for d in sorted(hits, key=lambda x: (hits[x], docs[x][0] or "", x)):
        if dry_run:
            title, doi = docs[d]
            result.removed.append(Removed(d, title, doi, hits[d], "would-remove",
                                          (names.get(d) or [None])[0]))
        else:
            result.removed.append(remove_document(conn, paths, d, hits[d]))
    return result


# --- 2. new downloads ----------------------------------------------------------

@dataclass
class Front:
    path: Path
    sha256: str
    doi: str | None
    meta_title: str | None
    pages: list[str]


def read_front(path: Path) -> Front:
    """sha256, page-1 DOI, metadata title and pages 1-2 of an incoming PDF."""
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)
    pages, title = [], None
    try:
        with pymupdf.open(path) as doc:
            if not doc.needs_pass:
                title = (doc.metadata or {}).get("title") or None
                for page in doc:
                    pages.append(clean_page(page.get_text()))
                    if len(pages) == 2:
                        break
    except Exception:  # noqa: BLE001 -- unreadable: only the name and bytes can be screened
        pages = []
    return Front(path, sha256_file(path), find_article_doi(pages[0]) if pages else None, title, pages)


@dataclass
class ScreenResult:
    refused: list[Removed] = field(default_factory=list)
    screened: int = 0
    disagree: list[tuple[str, str, str | None]] = field(default_factory=list)   # (file name, doi, crossref title)
    asked: Asked = field(default_factory=Asked)


def screen_incoming(conn: sqlite3.Connection, folder: Path, corpus: str, api=None, *,
                    dry_run: bool = False) -> ScreenResult:
    """Delete the retracted files among the new downloads in `folder`."""
    result = ScreenResult()
    fronts = [read_front(p) for p in incoming_pdfs(folder)]
    result.screened = len(fronts)
    hits: dict[Path, str] = {}
    for f in fronts:
        if is_refused(conn, doc_id=f.sha256, name=f.path.name):
            hits[f.path] = "known"
            continue
        reason = offline_signal(names=(f.path.name,), titles=(f.meta_title,), pages=f.pages)
        if reason:
            hits[f.path] = reason
    rest = [f for f in fronts if f.path not in hits and f.doi]
    _ask(conn, due(conn, [f.doi for f in rest], recheck=False), api, result.asked)
    found = crossref.checks(conn, [f.doi for f in rest])
    for f in rest:
        check = found.get(f.doi.lower())
        if check and check.retracted:
            if titles_agree([f.path.name, f.meta_title], check.title):
                hits[f.path] = "crossref"
            else:
                result.disagree.append((f.path.name, f.doi, check.title))
    for f in fronts:
        if f.path not in hits:
            continue
        title = f.meta_title or f.path.stem
        if dry_run:
            result.refused.append(Removed(f.sha256, title, f.doi, hits[f.path], "would-refuse", f.path.name))
            continue
        _record(conn, f.sha256, [f.path.name], f.doi, corpus, hits[f.path], "refused")
        conn.commit()
        f.path.unlink()
        result.refused.append(Removed(f.sha256, title, f.doi, hits[f.path], "refused", f.path.name))
    return result
