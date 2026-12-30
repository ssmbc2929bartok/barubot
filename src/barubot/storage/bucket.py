"""非公開バケットの型。パスはバケットの中の相対パス。"""

import builtins
from pathlib import Path
from typing import Protocol


class BucketStore(Protocol):
    def read_text(self, path: str) -> str:
        """中身を返す。ないときは FileNotFoundError。"""
        ...

    def write_text(self, path: str, text: str) -> None:
        """書き込む。あれば上書きする。"""
        ...

    def upload_file(self, path: str, local_path: Path) -> None:
        """手元のファイルをそのまま(バイト列で)上げる。あれば上書きする。"""
        ...

    def list(self, prefix: str) -> builtins.list[str]:
        """前方一致するパスを辞書順で返す。"""
        ...

    def delete(self, path: str) -> None:
        """消す。ないときは FileNotFoundError。"""
        ...

    def exists(self, path: str) -> bool:
        """あるかどうかを返す。"""
        ...
