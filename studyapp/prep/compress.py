"""Compress PDFs in place with Ghostscript (port of V2 src/modules/compress_pdf.py
and V3 compress_articles.ps1).

Safety, as in V2/V3:
- Ghostscript writes <name>.pdf.gstmp, a suffix no *.pdf glob matches, so an
  interrupted run never leaves a half-written "PDF".
- The original is replaced only by output that is verified (gs exit 0, %PDF
  header, >= 1 KB, same page count) AND strictly smaller; os.replace is atomic.
- Every run is logged in compression_log. A file whose current size equals
  its last logged out_bytes is skipped, and so is a hash-named file that was
  ever compressed: compressing twice re-downsamples the images again, and that
  loss is permanent. The V2/V3 logs were imported (`studyapp import-legacy`),
  so files they already compressed are known.
- The hash the original had is kept in original_files: dedupe recognises a second
  download of it, whose bytes are no longer anywhere.

Default scope is incoming files only (not yet hash-named): they are compressed
before `hash` names them, so their name is the hash of the stored bytes.
library=True also takes hash-named files that were never compressed; those keep
their name (it is their doc_id), as V2 did.
"""
from __future__ import annotations

import csv
import glob
import os
import shutil
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from studyapp import db
from studyapp.config import Paths
from studyapp.prep.common import incoming_pdfs, is_hash_named, now, sha256_file

PRESETS = ("screen", "ebook", "printer", "prepress")
DEFAULT_PRESET = "ebook"
TMP_SUFFIX = ".gstmp"
MIN_OUTPUT_BYTES = 1024
GS_TIMEOUT = 1800
COMPRESSED = "compressed"
IMPORT_STAGE = "compression_log_import"


def find_ghostscript() -> str:
    """GHOSTSCRIPT_PATH, then PATH, then the default Windows install location
    (the installer does not add itself to PATH)."""
    override = os.environ.get("GHOSTSCRIPT_PATH")
    if override:
        if os.path.isfile(override):
            return override
        raise RuntimeError(f"GHOSTSCRIPT_PATH points at a missing file: {override}")
    for name in (("gswin64c", "gswin32c", "gs") if os.name == "nt" else ("gs",)):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        candidates = []
        for root in (r"C:\Program Files\gs", r"C:\Program Files (x86)\gs"):
            candidates += glob.glob(os.path.join(root, "gs*", "bin", "gswin*c.exe"))
        if candidates:
            return sorted(candidates)[-1]
    raise RuntimeError("Ghostscript not found: install it, or set GHOSTSCRIPT_PATH in .env")


# --- Ledger ---------------------------------------------------------------------

def import_legacy_logs(conn: sqlite3.Connection, paths: Paths) -> int:
    """Copy the V2/V3 compression CSVs into compression_log, once (`studyapp import-legacy`)."""
    ledgers = paths.legacy_file("ledgers")
    if db.get_fingerprint(conn, IMPORT_STAGE) or ledgers is None:
        return 0
    rows = []
    for name in ("v2_compression_log.csv", "v3_article_compression_log.csv"):
        path = ledgers / name
        if not path.is_file():
            continue
        with open(path, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                try:
                    rows.append((r["timestamp"], r["file"], r["status"], int(r["in_bytes"]), int(r["out_bytes"]),
                                 r.get("preset") or None, int(r["pages"]) if r.get("pages") else None))
                except (KeyError, ValueError):
                    continue
    if not rows:
        return 0
    conn.executemany("INSERT INTO compression_log VALUES (?,?,?,?,?,?,?)", rows)
    db.set_fingerprint(conn, IMPORT_STAGE, str(len(rows)))
    conn.commit()
    return len(rows)


def _last_out_bytes(conn: sqlite3.Connection) -> dict[str, int]:
    """{file name: out_bytes of its latest log entry}."""
    return dict(conn.execute(
        "SELECT file, out_bytes FROM compression_log c WHERE rowid = "
        "(SELECT max(rowid) FROM compression_log WHERE file = c.file)"
    ).fetchall())


def _ever_compressed(conn: sqlite3.Connection) -> set[str]:
    """File names with any successful compression in the log."""
    return {f for (f,) in conn.execute("SELECT DISTINCT file FROM compression_log WHERE status = ?", (COMPRESSED,))}


# --- One file ----------------------------------------------------------------------

def _page_count(path: Path) -> tuple[int | None, str | None]:
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)
    try:
        with pymupdf.open(path) as doc:
            return (None, "password protected") if doc.needs_pass else (doc.page_count, None)
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)


def compress_one(pdf: Path, gs: str, preset: str) -> dict:
    """Compress one PDF in place. Never raises; returns a log row. The original
    is only ever replaced by a verified, strictly smaller file."""
    in_bytes = pdf.stat().st_size
    tmp = pdf.with_name(pdf.name + TMP_SUFFIX)
    row = {"at": now(), "file": pdf.name, "status": "error", "in_bytes": in_bytes,
           "out_bytes": in_bytes, "preset": preset, "pages": None, "original": None}
    try:
        pages, err = _page_count(pdf)
        if err:
            row["status"] = "unreadable-source"
            return row
        row["pages"] = pages
        proc = subprocess.run(
            [gs, "-sDEVICE=pdfwrite", "-dNOPAUSE", "-dBATCH", "-dQUIET", f"-dPDFSETTINGS=/{preset}",
             "-dAutoRotatePages=/None", "-o", str(tmp), str(pdf)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=GS_TIMEOUT,
        )
        if proc.returncode != 0 or not tmp.exists():
            row["status"] = "gs-failed"
            return row
        out_bytes = tmp.stat().st_size
        with open(tmp, "rb") as f:
            magic = f.read(4)
        if out_bytes < MIN_OUTPUT_BYTES or magic != b"%PDF":
            row["status"] = "bad-output"
            return row
        out_pages, out_err = _page_count(tmp)
        if out_err or out_pages != pages:
            row["status"] = "verify-failed"
            return row
        if out_bytes >= in_bytes:
            row["status"] = "kept-original"     # already compact: rewriting would only cost quality
            return row
        original = sha256_file(pdf)             # known after this only from original_files
        try:
            os.replace(tmp, pdf)
        except OSError:
            row["status"] = "locked"            # open in a reader
            return row
        row["status"], row["out_bytes"], row["original"] = COMPRESSED, out_bytes, original
        return row
    except subprocess.TimeoutExpired:
        row["status"] = "timeout"
        return row
    except Exception:  # noqa: BLE001
        return row
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# --- Driver ---------------------------------------------------------------------------

@dataclass
class CompressResult:
    todo: list[Path] = field(default_factory=list)
    skipped: int = 0                                     # already compressed (per the log)
    rows: list[dict] = field(default_factory=list)

    @property
    def bytes_in(self) -> int:
        return sum(r["in_bytes"] for r in self.rows)

    @property
    def bytes_out(self) -> int:
        return sum(r["out_bytes"] for r in self.rows)


def select_files(conn: sqlite3.Connection, folders: list[Path], library: bool, force: bool) -> tuple[list[Path], int]:
    """Skipped: a file at the size its last log entry left it, and a hash-named
    file ever compressed. Its name is its doc_id, so a logged compression was
    of this very document, even if its size changed since: 236 V2-compressed
    books were compressed again after V2 logged them, and a size match alone
    would have compressed them a third time. (An incoming download name can
    recur for a different file, so it keeps the size rule.)"""
    done = {} if force else _last_out_bytes(conn)
    ever = set() if force else _ever_compressed(conn)
    todo, skipped = [], 0
    for folder in folders:
        if not folder.is_dir():
            continue
        for stale in folder.glob("*" + TMP_SUFFIX):     # left by a killed run
            try:
                stale.unlink()
            except OSError:
                pass
        files = incoming_pdfs(folder)
        if library:
            files += sorted(f for f in folder.glob("*.pdf") if is_hash_named(f))
        for f in files:
            if done.get(f.name) == f.stat().st_size or (f.name in ever and is_hash_named(f)):
                skipped += 1
            else:
                todo.append(f)
    return todo, skipped


def compress(conn: sqlite3.Connection, paths: Paths, folders: list[Path], *, preset: str = DEFAULT_PRESET,
             jobs: int = 0, library: bool = False, limit: int | None = None, dry_run: bool = False,
             force: bool = False, progress=None) -> CompressResult:
    if preset not in PRESETS:
        raise ValueError(f"unknown preset {preset!r}; choose one of {', '.join(PRESETS)}")
    todo, skipped = select_files(conn, folders, library, force)
    # Largest first: keeps every worker busy to the end, and frees the most space soonest.
    todo.sort(key=lambda f: -f.stat().st_size)
    if limit is not None:
        todo = todo[:limit]
    result = CompressResult(todo=todo, skipped=skipped)
    if dry_run or not todo:
        return result

    gs = find_ghostscript()
    jobs = jobs or max(1, (os.cpu_count() or 4) - 2)
    with ThreadPoolExecutor(max_workers=jobs) as pool:     # the work is in gs subprocesses
        futures = [pool.submit(compress_one, f, gs, preset) for f in todo]
        for i, future in enumerate(as_completed(futures), 1):
            row = future.result()
            conn.execute("INSERT INTO compression_log VALUES (:at,:file,:status,:in_bytes,:out_bytes,:preset,:pages)", row)
            # A row left under this name belongs to an earlier file: `hash` would give it to this one.
            conn.execute("DELETE FROM original_files WHERE file = ?", (row["file"],))
            if row["original"]:
                conn.execute("INSERT OR REPLACE INTO original_files VALUES (?, ?)", (row["original"], row["file"]))
            conn.commit()       # per file: an interrupted run resumes where it stopped
            result.rows.append(row)
            if progress:
                progress(i, len(todo), row)
    return result
