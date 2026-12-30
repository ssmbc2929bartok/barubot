"""埋め込みを、Voyage AI の1回の上限(件数・トークン)の範囲でまとめて作る。"""

from collections.abc import Iterator, Sequence

from barubot.generation.tokens import estimate_tokens
from barubot.pipelines.progress import Progress, no_progress
from barubot.retrieval.embedder import MAX_BATCH_TEXTS, MAX_BATCH_TOKENS, Embedder


def batches(
    texts: Sequence[str],
    max_texts: int = MAX_BATCH_TEXTS,
    max_tokens: int = MAX_BATCH_TOKENS,
) -> Iterator[list[str]]:
    """件数とトークンの見積もりが上限を超えないように分ける(1件で上限を超えるものは1件で送る)。"""
    batch: list[str] = []
    tokens = 0
    for text in texts:
        size = estimate_tokens(text)
        if batch and (len(batch) >= max_texts or tokens + size > max_tokens):
            yield batch
            batch, tokens = [], 0
        batch.append(text)
        tokens += size
    if batch:
        yield batch


def embed_in_batches(
    embedder: Embedder, texts: Sequence[str], progress: Progress = no_progress
) -> list[list[float]]:
    """文書側の埋め込みを、`texts` と同じ順で返す。"""
    vectors: list[list[float]] = []
    progress(0, len(texts))
    for batch in batches(texts):
        vectors.extend(embedder.embed_documents(batch))
        progress(len(vectors), len(texts))
    return vectors
