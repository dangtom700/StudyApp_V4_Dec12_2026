"""Schema v24: the tables of `studyapp synth` join a database that has owner data in it."""
from studyapp import db

TABLES = ("synth_questions", "synth_claims", "synth_judgments", "idea_review")


def test_v23_becomes_v24_and_keeps_its_rows(source_paths):
    conn = db.connect(source_paths.db)
    for t in TABLES:
        conn.execute(f"DROP TABLE {t}")
    conn.execute("PRAGMA user_version = 23")
    conn.execute("INSERT INTO build_state (stage, fingerprint) VALUES ('mine', 'kept')")
    conn.commit()
    conn.close()
    conn = db.connect(source_paths.db)
    assert conn.execute("PRAGMA user_version").fetchone() == (24,)
    assert {t for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} >= set(TABLES)
    assert conn.execute("SELECT fingerprint FROM build_state WHERE stage = 'mine'").fetchone() == ("kept",)
    conn.close()
