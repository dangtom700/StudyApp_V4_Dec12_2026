import json
import sqlite3
from pathlib import Path

import pytest

from studyapp import db
from studyapp.config import Paths

# Three fake documents: one only in V2, one in both corpora, one only in V3.
SHA_BOOK = "a" * 64
SHA_BOTH = "b" * 64
SHA_ARTICLE = "c" * 64
SHA_EMPTY = "d" * 64       # scanned book: no usable text
SHA_V3_BOOK = "e" * 64     # long V3 file without a DOI

BOOK_TEXT = " ".join(f"thermodynamics{i % 7} entropy" for i in range(1300))  # 2,600 words
ARTICLE_TEXT = "Proton exchange membrane fuel cells (PEMFC) convert hydrogen. " * 40


def _make_v3_db(path: Path) -> None:
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE file_info (file_id TEXT PRIMARY KEY, source_path TEXT, file_name TEXT,
                                content_sha256 TEXT, page_count INTEGER, ingested_at TEXT);
        CREATE TABLE article_text (file_id TEXT PRIMARY KEY, full_text TEXT NOT NULL);
    """)
    rows = [
        ("10.1016/j.ijhydene.2019.07.169", SHA_BOTH, 12, ARTICLE_TEXT),
        ("10.1016/j.apenergy.2024.1", SHA_ARTICLE, 9, ARTICLE_TEXT + " more"),
        (f"sha256:{SHA_V3_BOOK}", SHA_V3_BOOK, 837, BOOK_TEXT),
    ]
    for file_id, sha, pages, text in rows:
        conn.execute("INSERT INTO file_info VALUES (?,?,?,?,?,?)",
                     (file_id, f"C:\\x\\{sha}.pdf", f"{sha}.pdf", sha, pages, "2026-01-01"))
        conn.execute("INSERT INTO article_text VALUES (?,?)", (file_id, text))
    conn.commit()
    conn.close()


@pytest.fixture
def source_paths(tmp_path) -> Paths:
    paths = Paths(
        root=tmp_path,
        db=tmp_path / "v4" / "test.db",
        v2_dir=tmp_path / "V2",
        v3_dir=tmp_path / "V3",
        books_dir=tmp_path / "books",
        articles_dir=tmp_path / "articles",
    )
    paths.v2_raw_text.mkdir(parents=True)
    (paths.v2_raw_text / f"{SHA_BOOK}.txt").write_text(BOOK_TEXT, encoding="utf-8")
    (paths.v2_raw_text / f"{SHA_BOTH}.txt").write_text(ARTICLE_TEXT, encoding="utf-8")
    (paths.v2_raw_text / f"{SHA_EMPTY}.txt").write_text("1\n2\n3\n iv \n", encoding="utf-8")

    paths.books_dir.mkdir()
    paths.book_names.write_text(json.dumps({
        SHA_BOOK: ["Engineering Thermodynamics_26_11_03_19_07_20.pdf", "dup name.pdf"],
        SHA_BOTH: ["fuel cell paper as book.pdf"],
    }), encoding="utf-8")

    _make_v3_db(paths.v3_db)
    paths.article_names.write_text(json.dumps({
        SHA_BOTH: "PEMFC-review_2019_IJHE.pdf",
        SHA_ARTICLE: "Apenergy-article.pdf",
    }), encoding="utf-8")
    return paths


@pytest.fixture
def v4(source_paths):
    conn = db.connect(source_paths.db)
    yield conn
    conn.close()
