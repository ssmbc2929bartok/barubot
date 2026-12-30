"""非公開バケットの偽物。中身は辞書に持つ。"""

import builtins


class FakeBucket:
    def __init__(self) -> None:
        self._files: dict[str, str] = {}

    def read_text(self, path: str) -> str:
        if path not in self._files:
            raise FileNotFoundError(path)
        return self._files[path]

    def write_text(self, path: str, text: str) -> None:
        self._files[path] = text

    def list(self, prefix: str) -> builtins.list[str]:
        return sorted(path for path in self._files if path.startswith(prefix))

    def delete(self, path: str) -> None:
        if path not in self._files:
            raise FileNotFoundError(path)
        del self._files[path]

    def exists(self, path: str) -> bool:
        return path in self._files
