"""Paths (from .env) and thresholds.

Only STUDYAPP_ROOT is absolute. Source paths are relative to it, and paths
stored in the database are relative to it too (HANDOFF.md gotcha 7).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent

# --- Thresholds -------------------------------------------------------------
CHUNK_WORDS = 1000          # target chunk size, no overlap (ARCHITECTURE.md L1)
CHUNK_MIN_TAIL_WORDS = 200  # a shorter last chunk is merged into the previous one
EMPTY_TEXT_MIN_WORDS = 50   # fewer alphabetic words than this -> text_status='empty'
BOOK_MIN_PAGES = 100        # provisional kind for a no-DOI V3 file (HANDOFF.md gotcha 2)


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
    root: Path          # project/ : the folder holding V2, V3, books/, articles/
    db: Path            # V4's own database
    v2_dir: Path
    v3_dir: Path
    books_dir: Path
    articles_dir: Path
    book_archive_dir: Path | None = None   # external drive holding most book PDFs
    legacy_dir: Path | None = None         # copies of V2/V3 files (scripts/preserve_legacy.py)

    def _or_legacy(self, original: Path, legacy_name: str) -> Path:
        """`original` while V2/V3 still exist, else the preserved copy."""
        if original.exists() or self.legacy_dir is None:
            return original
        return self.legacy_dir / legacy_name

    # Derived source locations (HANDOFF.md "Source data").
    @property
    def v2_raw_text(self) -> Path:
        return self._or_legacy(self.v2_dir / "data" / "raw_text", "v2_raw_text")

    @property
    def v2_wiki_topics(self) -> Path:
        return self._or_legacy(self.v2_dir / "wiki_topics", "wiki_topics")

    @property
    def fuel_cell_books_tsv(self) -> Path:
        return self._or_legacy(self.v2_dir / "prompts" / "fuel-cell-books-hash-to-title.tsv",
                               "fuel-cell-books-hash-to-title.tsv")

    @property
    def v3_db(self) -> Path:
        return self.v3_dir / "data" / "studyapp.db"

    @property
    def book_names(self) -> Path:
        return self.books_dir / "_original_names.json"

    @property
    def article_names(self) -> Path:
        return self._or_legacy(self.v3_dir / "data" / "article_hashes.json", "article_hashes.json")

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
        v2_dir=root / get("V2_DIR", "StudyApp_V2_May18_2024"),
        v3_dir=root / get("V3_DIR", "StudyApp_V3_Dec28_2024"),
        books_dir=root / get("BOOKS_DIR", "books"),
        articles_dir=root / get("ARTICLES_DIR", "articles"),
        # Absolute (another drive): Move-Pdf.ps1 moves books from books/ to here.
        book_archive_dir=Path(get("BOOK_ARCHIVE_DIR", "D:/")),
        legacy_dir=REPO_DIR / "legacy",
    )
