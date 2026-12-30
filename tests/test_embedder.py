import json
from collections.abc import Callable

import httpx
import pytest

from barubot.retrieval.embedder import EmbeddingError, VoyageEmbedder
from tests.fakes.voyage import FakeEmbedder, vector_for

Handler = Callable[[httpx.Request], httpx.Response]


def _embedder(handler: Handler) -> VoyageEmbedder:
    return VoyageEmbedder("voyage-key", http=httpx.Client(transport=httpx.MockTransport(handler)))


def _vector(value: float) -> list[float]:
    return [value] * 1024


def test_documents_request_and_order_by_index() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        # index の順に並んでいなくても、入力の順に並べ直す
        data = [
            {"object": "embedding", "embedding": _vector(0.2), "index": 1},
            {"object": "embedding", "embedding": _vector(0.1), "index": 0},
        ]
        return httpx.Response(200, json={"data": data, "usage": {"total_tokens": 4}})

    vectors = _embedder(handler).embed_documents(["一", "二"])

    assert vectors == [_vector(0.1), _vector(0.2)]
    body = json.loads(sent[0].content)
    assert body == {
        "input": ["一", "二"],
        "model": "voyage-4-large",
        "input_type": "document",
        "output_dimension": 1024,
    }
    assert sent[0].headers["Authorization"] == "Bearer voyage-key"
    assert str(sent[0].url) == "https://api.voyageai.com/v1/embeddings"


def test_query_uses_query_input_type() -> None:
    sent: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"embedding": _vector(0.3), "index": 0}]})

    assert _embedder(handler).embed_query("検索") == _vector(0.3)
    assert sent[0]["input_type"] == "query"


def test_empty_documents_do_not_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("呼ばない")

    assert _embedder(handler).embed_documents([]) == []


def test_too_many_texts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("呼ばない")

    with pytest.raises(ValueError):
        _embedder(handler).embed_documents(["a"] * 1001)


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(429, json={"detail": "rate"}),
        lambda r: httpx.Response(500, json={}),
        lambda r: httpx.Response(200, text="not json"),
        lambda r: httpx.Response(200, json={"data": []}),  # 件数が合わない
        lambda r: httpx.Response(200, json={"data": [{"embedding": [0.1], "index": 0}]}),  # 次元
    ],
)
def test_failures_become_embedding_error(handler: Handler) -> None:
    with pytest.raises(EmbeddingError):
        _embedder(handler).embed_query("x")


def test_fake_embedder_default_and_queued() -> None:
    fake = FakeEmbedder(responses=[EmbeddingError("落ちた")])
    with pytest.raises(EmbeddingError):
        fake.embed_query("a")
    assert fake.embed_documents(["a", "b"]) == [vector_for("a"), vector_for("b")]
    assert fake.embed_query("a") == vector_for("a")
    assert fake.calls[0] == ("query", ["a"])
