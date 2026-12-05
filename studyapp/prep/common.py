"""Helpers shared by the preparation stages."""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from studyapp.ingest.identity import is_sha256

QUARANTINE_DIR = "_duplicates"   # inside the folder: outside every *.pdf glob, never deleted


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def is_hash_named(path: Path) -> bool:
    return is_sha256(path.stem.lower()) and path.suffix.lower() == ".pdf"


def incoming_pdfs(folder: Path) -> list[Path]:
    """PDFs in `folder` not yet renamed to <sha256>.pdf."""
    if not folder.is_dir():
        return []
    return sorted(f for f in folder.iterdir()
                  if f.is_file() and f.suffix.lower() == ".pdf" and not is_hash_named(f))


def quarantine(path: Path, folder: Path) -> Path:
    """Move `path` into folder/_duplicates/, never overwriting what is there."""
    dest_dir = folder / QUARANTINE_DIR
    dest_dir.mkdir(exist_ok=True)
    dest = dest_dir / path.name
    n = 1
    while dest.exists():
        dest = dest_dir / f"{path.stem} ({n}){path.suffix}"
        n += 1
    shutil.move(str(path), str(dest))
    return dest


def record_name(conn: sqlite3.Connection, doc_id: str, source: str, name: str) -> None:
    """Add a download name for `doc_id` to file_names (after any it already has)."""
    seq = conn.execute(
        "SELECT coalesce(max(seq) + 1, 0) FROM file_names WHERE doc_id = ? AND source = ?", (doc_id, source)
    ).fetchone()[0]
    conn.execute(
        "INSERT OR IGNORE INTO file_names(doc_id, source, seq, name) VALUES (?,?,?,?)",
        (doc_id, source, seq, name),
    )
