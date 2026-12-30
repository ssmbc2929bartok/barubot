"""非公開バケットの偽物。中身は辞書に持つ。"""

import builtins
from pathlib import Path


class FakeBucket:
    def __init__(self) -> None:
        self._files: dict[str, str] = {}
        self.uploads: dict[str, bytes] = {}  # upload_file で上げたもの

    def read_text(self, path: str) -> str:
        if path not in self._files:
            raise FileNotFoundError(path)
        return self._files[path]

    def write_text(self, path: str, text: str) -> None:
        self._files[path] = text

    def upload_file(self, path: str, local_path: Path) -> None:
        self.uploads[path] = local_path.read_bytes()

    def list(self, prefix: str) -> builtins.list[str]:
        paths = set(self._files) | set(self.uploads)
        return sorted(path for path in paths if path.startswith(prefix))

    def delete(self, path: str) -> None:
        if path in self.uploads:
            del self.uploads[path]
            return
        if path not in self._files:
            raise FileNotFoundError(path)
        del self._files[path]

    def exists(self, path: str) -> bool:
        return path in self._files or path in self.uploads
