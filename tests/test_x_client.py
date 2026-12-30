import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from barubot.x_client.client import XApiClient
from barubot.x_client.errors import (
    XAuthExpiredError,
    XCreditDepletedError,
    XPermanentError,
    XTransientError,
)
from tests.fakes.x import FakeAccessToken, FakeXClient, make_post

Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler, tokens: FakeAccessToken | None = None) -> XApiClient:
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return XApiClient(tokens or FakeAccessToken(), http=http)


def _created(request: httpx.Request) -> httpx.Response:
    return httpx.Response(201, json={"data": {"id": "999", "text": "x"}})


def test_create_post_sends_text_with_user_token() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return _created(request)

    assert _client(handler).create_post("こんにちは") == "999"
    assert str(sent[0].url) == "https://api.x.com/2/tweets"
    assert sent[0].method == "POST"
    assert sent[0].headers["Authorization"] == "Bearer access-token"
    assert json.loads(sent[0].content) == {"text": "こんにちは"}


def test_reply_sends_in_reply_to() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return _created(request)

    assert _client(handler).reply("やあ", "111") == "999"
    assert sent[0] == {"text": "やあ", "reply": {"in_reply_to_tweet_id": "111"}}


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (400, {"title": "Invalid Request"}, XPermanentError),
        (403, {"title": "Forbidden"}, XPermanentError),
        (404, {"title": "Not Found"}, XPermanentError),
        (401, {"title": "Unauthorized"}, XTransientError),
        (429, {"title": "Too Many Requests"}, XTransientError),
        (500, {}, XTransientError),
        (503, {}, XTransientError),
        (402, {"type": "https://api.x.com/2/problems/credits-depleted"}, XCreditDepletedError),
        (402, {"type": "about:blank"}, XTransientError),
    ],
)
def test_status_codes_are_sorted_into_errors(
    status: int, body: dict[str, str], error: type[Exception]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    with pytest.raises(error) as raised:
        _client(handler).reply("やあ", "111")
    assert type(raised.value) is error  # 親ではなく、その種類そのもの


def test_permanent_is_judged_by_status_not_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # 文面が「やり直せ」と言っていても、403 は通らない種類
        return httpx.Response(403, json={"detail": "Please retry later"})

    with pytest.raises(XPermanentError):
        _client(handler).reply("やあ", "111")


def test_network_error_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("つながらない", request=request)

    with pytest.raises(XTransientError):
        _client(handler).create_post("x")


def test_auth_expired_passes_through() -> None:
    tokens = FakeAccessToken(errors=[XAuthExpiredError("切れた")])
    with pytest.raises(XAuthExpiredError):
        _client(_created, tokens).create_post("x")


def _post_body(**overrides: Any) -> dict[str, Any]:
    data = {
        "id": "222",
        "text": "@barubot やあ",
        "author_id": "u1",
        "conversation_id": "100",
        "created_at": "2026-12-30T13:20:00.000Z",
        "referenced_tweets": [{"type": "replied_to", "id": "100"}],
        **overrides,
    }
    return {
        "data": data,
        "includes": {"users": [{"id": "u1", "username": "someone", "name": "だれか"}]},
    }


def test_get_post_parses_fields() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=_post_body())

    post = _client(handler).get_post("222")

    assert post == make_post(
        "222",
        "@barubot やあ",
        conversation_id="100",
        created_at=datetime(2026, 12, 30, 13, 20, tzinfo=UTC),
        in_reply_to_post_id="100",
    )
    params = sent[0].url.params
    assert sent[0].url.path == "/2/tweets/222"
    assert params["expansions"] == "author_id"
    assert params["user.fields"] == "username,name"
    assert "referenced_tweets" in params["tweet.fields"]


def test_get_post_reads_referenced_posts_too() -> None:
    body = _post_body(referenced_posts=[{"type": "quoted", "id": "5"}])
    del body["data"]["referenced_tweets"]

    post = _client(lambda r: httpx.Response(200, json=body)).get_post("222")
    assert post is not None
    assert post.is_quote is True
    assert post.in_reply_to_post_id is None


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, json={"title": "Not Found"}),
        httpx.Response(200, json={"errors": [{"title": "Not Found Error"}]}),
    ],
)
def test_get_post_missing_is_none(response: httpx.Response) -> None:
    assert _client(lambda r: response).get_post("222") is None


def test_get_post_forbidden_still_raises() -> None:
    with pytest.raises(XPermanentError):
        _client(lambda r: httpx.Response(403, json={})).get_post("222")


def _page(ids: list[str], next_token: str | None) -> dict[str, Any]:
    meta: dict[str, Any] = {"result_count": len(ids)}
    if next_token:
        meta["next_token"] = next_token
    return {
        "data": [
            {"id": i, "text": f"t{i}", "author_id": "main", "created_at": "2026-12-30T00:00:00Z"}
            for i in ids
        ],
        "includes": {"users": [{"id": "main", "username": "bar", "name": "ばる"}]},
        "meta": meta,
    }


def test_user_posts_paginates_and_excludes_replies_and_reposts() -> None:
    sent: list[httpx.Request] = []
    pages = [_page(["30", "29"], "n2"), _page(["28"], None)]

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=pages.pop(0))

    posts = _client(handler).get_user_posts("main", since_id="10")

    assert [p.id for p in posts] == ["30", "29", "28"]
    assert posts[0].author_username == "bar"
    first, second = (r.url.params for r in sent)
    assert sent[0].url.path == "/2/users/main/tweets"
    assert first["exclude"] == "replies,retweets"
    assert first["since_id"] == "10"
    assert first["max_results"] == "100"
    assert "pagination_token" not in first
    assert second["pagination_token"] == "n2"


def test_user_posts_max_pages_and_no_since_id() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=_page(["30"], "more"))

    posts = _client(handler).get_user_posts("main", max_pages=1)
    assert [p.id for p in posts] == ["30"]
    assert len(sent) == 1
    assert "since_id" not in sent[0].url.params


def test_user_posts_empty() -> None:
    body = {"meta": {"result_count": 0}}
    assert _client(lambda r: httpx.Response(200, json=body)).get_user_posts("main") == []


def test_fake_x_client() -> None:
    fake = FakeXClient(reply_results=[XPermanentError("通らない", 403), "77"])
    with pytest.raises(XPermanentError):
        fake.reply("a", "1")
    assert fake.reply("b", "2") == "77"
    assert fake.create_post("c") == "1001"
    assert fake.replies == [("b", "2")]
    assert fake.posts == ["c"]
