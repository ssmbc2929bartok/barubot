"""Voyage AI の偽物。

応答の列(ベクトルの並びか例外)を仕込めば先頭から返す。列が空なら、
文字列から決まったベクトルを作って返す(同じ文字列なら同じベクトル)。
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field

DIMENSION = 1024


def vector_for(text: str) -> list[float]:
    """文字列から決まる 1024 次元のベクトル(テストで同じものを作り直せる)。"""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return [digest[i % len(digest)] / 255 + 0.001 for i in range(DIMENSION)]


@dataclass
class FakeEmbedder:
    responses: list[list[list[float]] | Exception] = field(default_factory=list)
    calls: list[tuple[str, list[str]]] = field(default_factory=list)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._next("document", list(texts))

    def embed_query(self, text: str) -> list[float]:
        return self._next("query", [text])[0]

    def _next(self, input_type: str, texts: list[str]) -> list[list[float]]:
        self.calls.append((input_type, texts))
        if self.responses:
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        return [vector_for(text) for text in texts]
