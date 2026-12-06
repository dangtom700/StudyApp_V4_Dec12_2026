import json

import pytest

from studyapp import db
from studyapp.config import Paths

SHA_BOOK = "a" * 64


@pytest.fixture
def source_paths(tmp_path) -> Paths:
    paths = Paths(
        root=tmp_path,
        db=tmp_path / "v4" / "test.db",
        books_dir=tmp_path / "books",
        articles_dir=tmp_path / "articles",
        legacy_dir=tmp_path / "legacy",
    )
    paths.books_dir.mkdir()
    paths.book_names.write_text(json.dumps({
        SHA_BOOK: ["Engineering Thermodynamics_26_11_03_19_07_20.pdf", "dup name.pdf"],
    }), encoding="utf-8")
    return paths


@pytest.fixture
def v4(source_paths):
    conn = db.connect(source_paths.db)
    yield conn
    conn.close()
