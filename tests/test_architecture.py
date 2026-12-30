"""部品どうしが呼び合わず、部品から流れ・入口を呼ばないこと(設計書 4. モジュール間)。"""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "barubot"
PARTS = ["storage", "x_client", "generation", "retrieval"]
UPPER = ["pipelines", "commands", "webhook"]


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # 相対 import は使わない決まりにしておく
                modules.add("." * node.level + (node.module or ""))
            elif node.module:
                modules.add(node.module)
    return modules


@pytest.mark.parametrize("part", PARTS)
def test_part_imports_only_itself(part: str) -> None:
    forbidden = [f"barubot.{other}" for other in PARTS + UPPER if other != part]
    for path in (PACKAGE / part).rglob("*.py"):
        for module in _imported_modules(path):
            assert not module.startswith("."), f"{path}: 相対 import {module}"
            for prefix in forbidden:
                assert module != prefix and not module.startswith(prefix + "."), (
                    f"{path.relative_to(PACKAGE)} が {module} を import している"
                )
