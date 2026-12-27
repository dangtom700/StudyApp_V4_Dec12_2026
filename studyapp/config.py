"""Paths (from .env) and thresholds.

Only STUDYAPP_ROOT is absolute. Source paths are relative to it, and paths
stored in the database are relative to it too (V2 and V3 stored absolute
Windows paths, which broke when folders moved).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent

# --- Thresholds -------------------------------------------------------------
CHUNK_WORDS = 1000          # target chunk size, no overlap (docs/architecture.md L1)
CHUNK_MIN_TAIL_WORDS = 200  # a shorter last chunk is merged into the previous one
EMPTY_TEXT_MIN_WORDS = 50   # fewer alphabetic words than this -> text_status='empty'
BOOK_MIN_PAGES = 100        # provisional kind of a PDF without a DOI (some V3 "articles" were books)
PROGRESS_EVERY = 1000        # every stage prints its progress each time N more documents are done


def _read_env_file(path: Path) -> dict[str, str]:
    """A minimal KEY=VALUE parser, so .env needs no extra dependency."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass(frozen=True)
class Paths:
    root: Path          # project/ : the folder holding books/, articles/ and this repo
    db: Path            # V4's own database
    books_dir: Path
    articles_dir: Path
    book_archive_dir: Path | None = None   # external drive holding most book PDFs
    legacy_dir: Path | None = None         # files kept from V2/V3 (read only by `studyapp import-legacy`)

    @property
    def book_names(self) -> Path:
        return self.books_dir / "_original_names.json"

    def legacy_file(self, name: str) -> Path | None:
        """A file or folder kept from V2/V3 in legacy/, or None. Everything V4
        needs from there is copied into the database by `studyapp import-legacy`;
        nothing else reads it, so the folder can be deleted afterwards."""
        return self.legacy_dir / name if self.legacy_dir is not None else None

    def rel(self, path: Path) -> str:
        """`path` relative to root, with forward slashes, for storing in the DB."""
        return Path(os.path.relpath(path, self.root)).as_posix()


def load_paths(env_file: Path | None = None) -> Paths:
    env = _read_env_file(env_file or REPO_DIR / ".env")
    get = lambda key, default: os.environ.get(key) or env.get(key) or default  # noqa: E731

    root = Path(get("STUDYAPP_ROOT", REPO_DIR.parent))
    db = Path(get("V4_DB", "data/studyapp_v4.db"))
    if not db.is_absolute():
        db = REPO_DIR / db
    return Paths(
        root=root,
        db=db,
        books_dir=root / get("BOOKS_DIR", "books"),
        articles_dir=root / get("ARTICLES_DIR", "articles"),
        # Absolute (another drive): Move-Pdf.ps1 moves books from books/ to here.
        book_archive_dir=Path(get("BOOK_ARCHIVE_DIR", "D:/")),
        legacy_dir=REPO_DIR / "legacy",
    )
