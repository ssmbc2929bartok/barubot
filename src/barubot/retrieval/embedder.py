"""Voyage AI の埋め込み(voyage-4-large、1024次元)。

公式ライブラリ voyageai が Python 3.15 に未対応のため、REST API を httpx で直接呼ぶ。
1回に送れる量には上限がある。分けて送るのは呼び出し側(pipelines)が受け持つ。
"""

from collections.abc import Sequence
from typing import Literal, Protocol

import httpx

EMBEDDINGS_URL = "https://api.voyageai.com/v1/embeddings"
MODEL = "voyage-4-large"
DIMENSION = 1024
# 1回のリクエストの上限(voyage-4-large。公式ドキュメント)
MAX_BATCH_TEXTS = 1000
MAX_BATCH_TOKENS = 120_000


class EmbeddingError(Exception):
    """埋め込みの呼び出しに失敗した(返信では、検索なしで材料を選ぶのに使う)。"""


class Embedder(Protocol):
    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """文書側の埋め込み(`input_type="document"`)。並びは `texts` と同じ順。"""
        ...

    def embed_query(self, text: str) -> list[float]:
        """検索側の埋め込み(`input_type="query"`)。"""
        ...


class VoyageEmbedder:
    def __init__(self, api_key: str, http: httpx.Client | None = None) -> None:
        self._http = http or httpx.Client(timeout=60)
        self._headers = {"Authorization": f"Bearer {api_key}"}

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._embed(texts, "document")

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text], "query")[0]

    def _embed(
        self, texts: Sequence[str], input_type: Literal["document", "query"]
    ) -> list[list[float]]:
        if len(texts) > MAX_BATCH_TEXTS:
            raise ValueError(f"1回に送れるのは {MAX_BATCH_TEXTS} 件まで({len(texts)} 件)")
        try:
            response = self._http.post(
                EMBEDDINGS_URL,
                headers=self._headers,
                json={
                    "input": list(texts),
                    "model": MODEL,
                    "input_type": input_type,
                    "output_dimension": DIMENSION,
                },
            )
            response.raise_for_status()
            items = sorted(response.json()["data"], key=lambda item: item["index"])
            vectors = [[float(x) for x in item["embedding"]] for item in items]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise EmbeddingError(f"Voyage AI の呼び出しに失敗した: {error}") from error
        if len(vectors) != len(texts) or any(len(v) != DIMENSION for v in vectors):
            raise EmbeddingError("Voyage AI の応答の件数か次元が合わない")
        return vectors
