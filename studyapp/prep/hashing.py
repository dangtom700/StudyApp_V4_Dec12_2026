"""Rename incoming PDFs to <sha256>.pdf, keeping their download names.

Port of V3 src/hash_articles.py. Runs after compression (V3 order), so a new
file's name is the hash of the bytes that are actually stored, and becomes its
doc_id. The download name goes into file_names (the title), every rename into
rename_log (the record for undoing one), and the file's compression_log rows
follow it to its new name.

A file whose bytes are already in the library (same hash as a document, or an
existing <sha256>.pdf in the folder) is deleted instead (its name is recorded
first; rename_log notes it as '(deleted)'); dedupe normally catches these first.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from studyapp.config import Paths
from studyapp.prep.common import incoming_pdfs, now, record_name, sha256_file


@dataclass
class HashResult:
    renamed: list[tuple[str, str]] = field(default_factory=list)       # (old name, sha256)
    duplicates: list[tuple[str, str]] = field(default_factory=list)    # (old name, sha256)
    skipped: list[tuple[str, str]] = field(default_factory=list)       # (old name, reason)


def _folder_label(paths: Paths, folder: Path) -> str:
    try:
        return paths.rel(folder)
    except ValueError:          # another drive
        return folder.as_posix()


def hash_incoming(conn: sqlite3.Connection, paths: Paths, folder: Path, corpus: str,
                  dry_run: bool = False) -> HashResult:
    assert corpus in ("articles", "books")
    result = HashResult()
    label = _folder_label(paths, folder)
    library = {r[0] for r in conn.execute("SELECT doc_id FROM documents")}

    for f in incoming_pdfs(folder):
        try:
            sha = sha256_file(f)
        except OSError as exc:
            result.skipped.append((f.name, exc.strerror or str(exc)))
            continue
        target = folder / f"{sha}.pdf"
        duplicate = target.exists() or sha in library
        if dry_run:
            (result.duplicates if duplicate else result.renamed).append((f.name, sha))
            continue
        # The name is recorded before the file moves: if the move fails or the
        # run is killed, the name is still findable under its hash.
        record_name(conn, sha, corpus, f.name)
        try:
            if duplicate:
                f.unlink()             # the same bytes are already stored
                conn.execute("INSERT INTO rename_log VALUES (?,?,?,?,?,?)",
                             (now(), label, f.name, "(deleted)", sha, "duplicate"))
                result.duplicates.append((f.name, sha))
            else:
                os.rename(f, target)   # never overwrites: target checked above, and Windows refuses
                conn.execute("INSERT INTO rename_log VALUES (?,?,?,?,?,?)",
                             (now(), label, f.name, target.name, sha, "rename"))
                # Re-key its compression history to the new name, or a later
                # library compress would see it as never compressed (V3's
                # rekey_compression_log). Same size, so the skip rule still holds.
                conn.execute("UPDATE compression_log SET file = ? WHERE file = ?", (target.name, f.name))
                conn.execute("UPDATE original_files SET file = ? WHERE file = ?", (target.name, f.name))
                result.renamed.append((f.name, sha))
        except OSError as exc:      # typically the PDF is open in a reader
            result.skipped.append((f.name, exc.strerror or str(exc)))
        conn.commit()
    return result
