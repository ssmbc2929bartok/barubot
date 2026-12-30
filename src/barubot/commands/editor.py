"""エディタ(環境変数 EDITOR)を開いて書かせる共通の関数(init・add-situations で使う)。"""

import os
import shlex
import subprocess
import tempfile
from pathlib import Path

CUT_LINE = "# ---- この線から下は消えます(線より上に書いて、保存して閉じる) ----"


class EditorNotSetError(Exception):
    """EDITOR が設定されていない。"""


class EditorFailedError(Exception):
    """エディタが失敗で終わった。"""


def require_editor() -> list[str]:
    """EDITOR を読む。未設定ならエラー(AI を呼ぶ前に確かめる)。"""
    editor = os.environ.get("EDITOR", "").strip()
    if not editor:
        raise EditorNotSetError(
            "環境変数 EDITOR を設定してください(例:export EDITOR='code --wait'、export EDITOR=vim)"
        )
    return shlex.split(editor)


def edit_text(initial: str = "", note: str = "") -> str:
    """エディタで書かせて、保存した中身を返す。

    `note` を渡すと、区切りの線の下に参考として出し、戻すときに線から下を消す。
    """
    command = require_editor()
    body = initial if not note else f"{initial}\n\n{CUT_LINE}\n{note}\n"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "barubot.txt"
        path.write_text(body, encoding="utf-8")
        result = subprocess.run([*command, str(path)], check=False)
        if result.returncode != 0:
            raise EditorFailedError(f"エディタが終了コード {result.returncode} で終わった")
        text = path.read_text(encoding="utf-8")
    if CUT_LINE in text:
        text = text.split(CUT_LINE, 1)[0]
    return text.strip()
