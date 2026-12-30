"""公開の設定・データを読むときの起点。"""

import os
from pathlib import Path


def repo_root() -> Path:
    """環境変数 BARUBOT_ROOT があればそのパス、なければ現在の作業ディレクトリを返す。"""
    root = os.environ.get("BARUBOT_ROOT")
    return Path(root) if root is not None else Path.cwd()
