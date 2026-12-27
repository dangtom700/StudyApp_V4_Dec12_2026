import pytest

from studyapp import cli


@pytest.mark.parametrize("argv", [[], ["ingest"], ["vectors"], ["query"], ["stats"], ["dedupe"], ["sweep"], ["compress"], ["hash"], ["add"], ["enrich"], ["cite"], ["missing"], ["titles"], ["vocab"], ["concept"], ["profiles"], ["define"], ["tag"], ["related"], ["eval"], ["prompts"], ["tags"], ["review"], ["fts"], ["search"], ["recommend"], ["meta"], ["export"], ["import-legacy"], ["coverage"], ["reports"], ["crossref"], ["acquisitions"], ["trends"], ["queue"], ["flashcards"], ["dossier"]])
def test_every_command_parses_help(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([*argv, "--help"])
    assert exc.value.code == 0
    assert "usage: studyapp" in capsys.readouterr().out


def test_one_writing_stage_at_a_time(tmp_path, monkeypatch, capsys):
    from studyapp.runlock import Busy, lock_path, stage_lock
    db = tmp_path / "data" / "x.db"
    with stage_lock(db, "tag --jobs 10"):
        with pytest.raises(Busy, match=r"pid \d+: studyapp tag --jobs 10"):    # says who holds it
            with stage_lock(db, "fts"):
                pass
        monkeypatch.setenv("V4_DB", str(db))
        assert cli.main(["vocab"]) == 1                                         # refused before it starts
        assert "another studyapp stage is running" in capsys.readouterr().err
    with stage_lock(db, "fts"):                                                 # released on exit
        pass
    assert lock_path(db).exists()


def test_read_only_and_owner_commands_take_no_lock():
    for command in ("query", "search", "stats", "concept", "tags", "cite", "missing", "recommend", "meta", "review"):
        assert command not in cli.LOCKED_COMMANDS
    assert "related" in cli.LOCKED_COMMANDS and "prompts" in cli.LOCKED_COMMANDS                                     # rewrites every document's list


def test_progress_is_printed_every_n_documents_and_at_the_end(monkeypatch):
    monkeypatch.setattr(cli.config, "PROGRESS_EVERY", 500)
    shown = []
    progress = cli._every(lambda done, total: shown.append(done))
    for done in [*range(30, 1240, 30), 1234]:      # batches that never land on a multiple of 500
        progress(done, 1234)
    assert shown == [510, 1020, 1234]
    shown.clear()
    for done in range(1, 601):                     # the same callback on a second, shorter stage
        progress(done, 600)
    assert shown == [500, 600]
