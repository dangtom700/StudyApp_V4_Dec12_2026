import pytest

from studyapp import cli


@pytest.mark.parametrize("argv", [[], ["ingest"], ["vectors"], ["query"], ["stats"], ["dedupe"], ["sweep"], ["compress"], ["hash"], ["add"], ["enrich"], ["cite"], ["missing"], ["titles"], ["vocab"], ["concept"], ["define"], ["tag"], ["eval"], ["tags"], ["review"], ["fts"], ["search"], ["recommend"], ["meta"], ["export"], ["import-legacy"]])
def test_every_command_parses_help(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([*argv, "--help"])
    assert exc.value.code == 0
    assert "usage: studyapp" in capsys.readouterr().out
