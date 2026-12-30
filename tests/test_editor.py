import sys
from pathlib import Path

import pytest

from barubot.commands import editor


def _script(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake_editor.py"
    script.write_text(body, encoding="utf-8")
    return f"{sys.executable} {script}"


def test_edit_text_returns_text_above_cut_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 開いたファイルの先頭に書き足すエディタ
    body = (
        "import sys, pathlib\n"
        "p = pathlib.Path(sys.argv[1])\n"
        "old = p.read_text(encoding='utf-8')\n"
        "p.write_text('書いた\\n\\n二段落目\\n' + old, encoding='utf-8')\n"
    )
    monkeypatch.setenv("EDITOR", _script(tmp_path, body))
    assert editor.edit_text("", "参考の文") == "書いた\n\n二段落目"


def test_edit_text_keeps_initial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDITOR", _script(tmp_path, "pass\n"))
    assert editor.edit_text("食べもの\n天気") == "食べもの\n天気"


def test_editor_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDITOR", _script(tmp_path, "raise SystemExit(3)\n"))
    with pytest.raises(editor.EditorFailedError):
        editor.edit_text("x")


@pytest.mark.parametrize("value", [None, "", "  "])
def test_editor_unset(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("EDITOR", raising=False)
    else:
        monkeypatch.setenv("EDITOR", value)
    with pytest.raises(editor.EditorNotSetError):
        editor.require_editor()
