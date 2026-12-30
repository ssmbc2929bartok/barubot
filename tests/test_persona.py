from pathlib import Path

import pytest

from barubot.storage.persona import load_persona

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_repo_persona() -> None:
    assert load_persona(REPO_ROOT).startswith("## ばるぼっとの口調・性格の設定文")


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_persona(tmp_path)
