import re

from typer.testing import CliRunner

from barubot.commands.cli import app

runner = CliRunner()

# 色・太字などの制御文字(ESC [ ... m)
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


def test_version() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout == "barubot 0.1.0\n"


def test_no_args_shows_help() -> None:
    result = runner.invoke(app, [])
    # CI(GitHub Actions)ではヘルプに色がつくので、色の制御文字を外して比べる
    output = ANSI_ESCAPE.sub("", result.output)

    assert "Usage:" in output
    assert "--version" in output
