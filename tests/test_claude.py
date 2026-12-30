import json

import anthropic
import httpx2
import pytest

from barubot.generation.claude import MODEL, ClaudeGenerator
from barubot.generation.errors import GenerationCallError
from tests.fakes.claude import FakeTextGenerator


def _client(handler: object) -> anthropic.Anthropic:
    http = httpx2.Client(transport=httpx2.MockTransport(handler))  # type: ignore[arg-type]
    return anthropic.Anthropic(api_key="test", http_client=http, max_retries=0)


def _message(*texts: str) -> dict[str, object]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": [{"type": "text", "text": t} for t in texts],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def test_sends_haiku_without_temperature() -> None:
    sent: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=_message('{"a":', " 1}"))

    text = ClaudeGenerator(_client(handler)).generate("設定文", "相手の発言", max_tokens=500)

    assert text == '{"a": 1}'  # 文章の部分をつなげて返す
    body = sent[0]
    assert body["model"] == "claude-haiku-5-5"
    assert body["max_tokens"] == 500
    assert body["system"] == "設定文"
    assert body["messages"] == [{"role": "user", "content": "相手の発言"}]
    assert "temperature" not in body


@pytest.mark.parametrize("status", [400, 429, 500, 529])
def test_api_errors_become_generation_call_error(status: int) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status, json={"type": "error", "error": {"type": "x", "message": "m"}}
        )

    with pytest.raises(GenerationCallError):
        ClaudeGenerator(_client(handler)).generate("s", "u", max_tokens=10)


def test_connection_error_becomes_generation_call_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("つながらない", request=request)

    with pytest.raises(GenerationCallError):
        ClaudeGenerator(_client(handler)).generate("s", "u", max_tokens=10)


def test_fake_returns_queued_responses_in_order() -> None:
    fake = FakeTextGenerator(responses=["一", GenerationCallError("落ちた"), "三"])
    assert fake.generate("s", "u", 1) == "一"
    with pytest.raises(GenerationCallError):
        fake.generate("s", "u", 1)
    assert fake.generate("s", "u", 1) == "三"
    assert len(fake.calls) == 3
