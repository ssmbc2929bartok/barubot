from typer.testing import CliRunner

from barubot.commands.cli import app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout == "barubot 0.1.0\n"


def test_no_args_shows_help() -> None:
    result = runner.invoke(app, [])

    assert "Usage:" in result.output
    assert "--version" in result.output
