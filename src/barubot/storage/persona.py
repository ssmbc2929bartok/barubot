"""口調・性格の設定文の読み込み。"""

from pathlib import Path

from barubot.storage.paths import repo_root


def load_persona(root: Path | None = None) -> str:
    """`root` の `persona/persona.md` をそのまま返す。"""
    base = repo_root() if root is None else root
    return (base / "persona" / "persona.md").read_text(encoding="utf-8")
