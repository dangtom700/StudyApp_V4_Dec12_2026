"""Screen incoming PDFs against the whole library before they join it.

Port of V2 src/modules/dedupe_pdf.py, matched against V4's database instead
of a folder listing, so books parked on the external drive count too. Tiers,
cheapest first; the first hit wins:

  1. sha256      the same bytes are already a document
     original    ... or are the bytes a document had before it was compressed
  2. filename    this download name is already recorded for a document
  3. doi         page 1 carries the DOI of a document already in the library
     original-size  a document had this size and page count before it was compressed,
                 and the title or the text agrees (SAME_ORIGINAL)
  4. text-hash   identical canonical text (a compressed copy of the same file)
  5. text-fuzzy  estimated Jaccard >= threshold over 5-word shingles, against
                 documents whose text length is within LENGTH_BAND
  then incoming-twin: the same file twice in one batch; the larger copy stays.

V2's structural tier (page count + page sizes, for scans with no text) is not
ported: it was report-only by default, and a scan with no text layer is
reported here as unscreened instead.

Duplicates are deleted (2026-12-06; before, they were moved to
<folder>/_duplicates/). The duplicate's download name is recorded against the
copy kept first, and every decision is logged in dedupe_log. dry_run changes
nothing. Since a wrong match is now permanent, the weakest tiers (filename,
original-size, text-fuzzy) are overruled when both files carry a DOI and the DOIs differ: two
papers whose download names were cut to the same ~60 characters, or two
papers on one template. (All 171 filename-tier duplicates of the 2026-12-06
run had the same DOI as their keeper.)

A paper is never a duplicate of a notice about it (corrigendum, erratum, withdrawal), nor
the notice of the paper: such a pair is passed over by the filename, doi, original-size
and text-fuzzy tiers. A corrigendum that carried its paper's DOI had the paper deleted (2026-12-19).

Originals (2026-12-25): a doc_id is the hash of the compressed bytes, so a second
download of a compressed file matched nothing exactly, and 18 got in past the text
tiers too. `compress` now records the original's hash. For files compressed before,
compression_log has the original's size and page count; 2 of the library's 20 pairs
agreeing on both were different papers (1-2 MB), hence the second signal.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from studyapp.ingest.identity import find_article_doi, is_notice
from studyapp.ingest.pdf import PAGE_SEP, clean_page
from studyapp.prep import fingerprint as fp
from studyapp.prep.common import incoming_pdfs, now, record_name, sha256_file
from studyapp.use.display import display_title

FUZZY_THRESHOLD = 0.95
SAME_ORIGINAL = 0.5    # text overlap that confirms a size and page count match when the titles differ
LENGTH_BAND = 0.02     # compression keeps the text layer; 2% is slack for re-subset fonts


@dataclass
class Incoming:
    path: Path
    size: int
    sha256: str
    doi: str | None
    canon: str
    canon_sha: str | None
    pages: int | None = None


@dataclass
class Decision:
    name: str
    keeper: str | None       # doc_id (or the twin's file name) kept; None = unique
    tier: str
    score: float
    action: str


@dataclass
class DedupeResult:
    decisions: list[Decision] = field(default_factory=list)
    unscreened: list[str] = field(default_factory=list)   # no text layer and no exact match

    @property
    def duplicates(self) -> list[Decision]:
        return [d for d in self.decisions if d.keeper is not None]

    @property
    def unique(self) -> list[Decision]:
        return [d for d in self.decisions if d.keeper is None]


def read_incoming(path: Path) -> Incoming:
    """Hash the file and read just enough text from the front to fingerprint it,
    cleaned and joined exactly as ingest stores library text."""
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)
    pages, size, n_pages = [], 0, None
    try:
        with pymupdf.open(path) as doc:
            if not doc.needs_pass:
                n_pages = doc.page_count
                for page in doc:
                    pages.append(clean_page(page.get_text()))
                    size += len(pages[-1])
                    if size >= fp.READ_CHARS:
                        break
    except Exception:  # noqa: BLE001 -- unreadable: falls back to the byte/name tiers
        pages = []
    canon = fp.canonical(PAGE_SEP.join(pages)[: fp.READ_CHARS])
    return Incoming(path, path.stat().st_size, sha256_file(path),
                    find_article_doi(pages[0]) if pages else None, canon, fp.text_sha(canon), n_pages)


def _other_doi(conn: sqlite3.Connection, inc: Incoming, doc_id: str) -> bool:
    """Do the incoming file and the library document carry different DOIs?"""
    if not inc.doi:
        return False
    row = conn.execute("SELECT doi FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    return bool(row and row[0]) and row[0].lower() != inc.doi.lower()


def _other_paper(conn: sqlite3.Connection, inc: Incoming, doc_id: str) -> bool:
    """Is one of the two a notice about a paper (by its title or download name), the other not?"""
    row = conn.execute("SELECT title FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    return is_notice(row and row[0]) != is_notice(inc.path.name)


def _title_key(name: str) -> str:
    """A title or download name without its extension, download time, copy number and punctuation."""
    return " ".join(re.findall(r"\w+", display_title(re.sub(r"(?i)\.pdf$", "", name)).casefold()))


def _by_original_size(conn: sqlite3.Connection, inc: Incoming) -> str | None:
    """The document compressed from a file of this size and page count, if its title or text agrees."""
    if not inc.pages:
        return None
    for doc_id, title in conn.execute(
            "SELECT DISTINCT d.doc_id, d.title FROM compression_log l JOIN documents d ON l.file = d.doc_id || '.pdf' "
            "WHERE l.in_bytes = ? AND l.pages = ? AND l.status = 'compressed' ORDER BY d.doc_id",
            (inc.size, inc.pages)).fetchall():
        if _other_doi(conn, inc, doc_id) or _other_paper(conn, inc, doc_id):
            continue
        names = [title or "", *(n for (n,) in conn.execute("SELECT name FROM file_names WHERE doc_id = ?", (doc_id,)))]
        mine = _title_key(inc.path.name)
        if mine and mine in {_title_key(n) for n in names if n}:
            return doc_id
        sketch = fp.sketch(inc.canon)
        if sketch and fp.jaccard(sketch, fp.library_sketch(conn, doc_id)) >= SAME_ORIGINAL:
            return doc_id
    return None


def _match(conn: sqlite3.Connection, inc: Incoming, threshold: float) -> tuple[str, str, float] | None:
    one = lambda sql, *a: conn.execute(sql, a).fetchone()  # noqa: E731
    if one("SELECT 1 FROM documents WHERE doc_id = ?", inc.sha256):
        return inc.sha256, "sha256", 1.0
    row = one("SELECT d.doc_id FROM original_files o JOIN documents d ON o.file = d.doc_id || '.pdf' "
              "WHERE o.sha256 = ?", inc.sha256)
    if row:
        return row[0], "original", 1.0
    row = one("SELECT doc_id FROM file_names WHERE name = ? AND doc_id IN (SELECT doc_id FROM documents)", inc.path.name)
    if row and not _other_doi(conn, inc, row[0]) and not _other_paper(conn, inc, row[0]):
        return row[0], "filename", 1.0
    if inc.doi:
        for (doc_id,) in conn.execute("SELECT doc_id FROM documents WHERE lower(doi) = lower(?) ORDER BY doc_id",
                                      (inc.doi,)).fetchall():
            if not _other_paper(conn, inc, doc_id):
                return doc_id, "doi", 1.0
    doc_id = _by_original_size(conn, inc)
    if doc_id:
        return doc_id, "original-size", 1.0
    if inc.canon_sha:
        row = one("SELECT doc_id FROM doc_fingerprints WHERE canon_sha = ? ORDER BY doc_id", inc.canon_sha)
        if row:
            return row[0], "text-hash", 1.0
        mine = fp.sketch(inc.canon)
        if mine:
            n = len(inc.canon)
            lo, hi = n * (1 - LENGTH_BAND), n * (1 + LENGTH_BAND)
            best, best_doc = 0.0, None
            for (doc_id,) in conn.execute(
                "SELECT doc_id FROM doc_fingerprints WHERE canon_sha IS NOT NULL AND n_chars BETWEEN ? AND ?", (lo, hi)
            ).fetchall():
                score = fp.jaccard(mine, fp.library_sketch(conn, doc_id))
                if score > best:
                    best, best_doc = score, doc_id
            if (best_doc and best >= threshold and not _other_doi(conn, inc, best_doc)
                    and not _other_paper(conn, inc, best_doc)):
                return best_doc, "text-fuzzy", round(best, 4)
    return None


def _resolve(conn, inc: Incoming, keeper: str, tier: str, score: float, corpus: str, dry_run: bool) -> Decision:
    if dry_run:
        action = "would-delete"
    else:
        # Record the name first: once the file is gone, its download name is all that's lost.
        if tier != "incoming-twin":
            record_name(conn, keeper, corpus, inc.path.name)
        inc.path.unlink()
        action = "deleted"
        conn.execute("INSERT INTO dedupe_log VALUES (?,?,?,?,?,?)",
                     (now(), action, inc.path.name, keeper, tier, score))
        conn.commit()
    return Decision(inc.path.name, keeper, tier, score, action)


@dataclass
class SweepGroup:
    tier: str                 # text-hash | doi
    key: str
    keeper: str               # the copy V2's rule would keep: largest file, then smallest id
    others: list[str]


def sweep(conn: sqlite3.Connection) -> list[SweepGroup]:
    """Documents already in the library more than once (V2 --dedupeSweep), by
    identical canonical text or a shared DOI. Report only: removing a library
    copy is the owner's decision."""
    fp.update_fingerprints(conn)
    size = dict(conn.execute("SELECT doc_id, coalesce(file_size, 0) FROM documents").fetchall())
    keeper_order = lambda d: (-size.get(d, 0), d)  # noqa: E731 -- the larger is the uncompressed original
    groups: list[SweepGroup] = []
    seen: set[frozenset[str]] = set()
    for tier, sql in (
        ("text-hash", "SELECT canon_sha, group_concat(doc_id) FROM doc_fingerprints "
                      "WHERE canon_sha IS NOT NULL GROUP BY canon_sha HAVING count(*) > 1"),
        ("doi", "SELECT lower(doi), group_concat(doc_id) FROM documents WHERE doi IS NOT NULL "
                "GROUP BY lower(doi) HAVING count(*) > 1"),
    ):
        for key, ids in conn.execute(sql).fetchall():
            members = sorted(ids.split(","), key=keeper_order)
            if frozenset(members) in seen:      # already reported by the text tier
                continue
            seen.add(frozenset(members))
            groups.append(SweepGroup(tier, key, members[0], members[1:]))
    return groups


def dedupe(conn: sqlite3.Connection, folder: Path, corpus: str, *, dry_run: bool = False,
           threshold: float = FUZZY_THRESHOLD, progress=None) -> DedupeResult:
    result = DedupeResult()
    files = incoming_pdfs(folder)
    if not files:
        return result
    fp.update_fingerprints(conn)

    unmatched: list[Incoming] = []
    for i, path in enumerate(files, 1):
        inc = read_incoming(path)
        hit = _match(conn, inc, threshold)
        if hit:
            result.decisions.append(_resolve(conn, inc, *hit, corpus, dry_run))
        else:
            unmatched.append(inc)
        if progress:
            progress(i, len(files))
    conn.commit()   # sketches cached by the fuzzy tier

    # The same file twice in this batch: keep the larger (likely the uncompressed original).
    groups: dict[tuple[str, str], list[Incoming]] = {}
    for inc in unmatched:
        key = ("t", inc.canon_sha) if inc.canon_sha else ("b", inc.sha256)
        groups.setdefault(key, []).append(inc)
    for members in groups.values():
        members.sort(key=lambda m: (-m.size, m.path.name))
        survivor = members[0]
        result.decisions.append(Decision(survivor.path.name, None, "", 0.0, "unique"))
        if survivor.canon_sha is None:
            result.unscreened.append(survivor.path.name)
        for twin in members[1:]:
            result.decisions.append(_resolve(conn, twin, survivor.path.name, "incoming-twin", 1.0, corpus, dry_run))
    return result
