from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest

from barubot.x_client.auth import XTokenRefresher
from barubot.x_client.errors import XAuthExpiredError, XTransientError

NOW = datetime(2026, 12, 30, 13, 0, tzinfo=UTC)


@dataclass
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: datetime


@dataclass
class MemoryTokenStore:
    """トークンの置き場所の偽物(本物の Firestore の部品は test_x_auth_store.py で確かめる)。"""

    tokens: Tokens | None
    lock_until: datetime | None = None
    saved: list[Tokens] = field(default_factory=list)
    released: int = 0
    # 印を取れなかったときに、ほかの所が書いたことにするトークン
    written_by_other: Tokens | None = None

    def load_x_tokens(self) -> Tokens | None:
        return self.tokens

    def try_lock_x_token_refresh(self, now: datetime, until: datetime) -> bool:
        if self.lock_until is not None and self.lock_until > now:
            if self.written_by_other is not None:
                self.tokens = self.written_by_other
            return False
        self.lock_until = until
        return True

    def save_x_tokens(
        self, access_token: str, refresh_token: str, expires_at: datetime, now: datetime
    ) -> None:
        self.tokens = Tokens(access_token, refresh_token, expires_at)
        self.saved.append(self.tokens)
        self.lock_until = None

    def release_x_token_lock(self) -> None:
        self.released += 1
        self.lock_until = None


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _refresher(
    store: MemoryTokenStore, handler: httpx.MockTransport | None = None, clock: Clock | None = None
) -> XTokenRefresher:
    clock = clock or Clock()
    return XTokenRefresher(
        client_id="cid",
        client_secret="csecret",
        store=store,
        http=httpx.Client(transport=handler or httpx.MockTransport(_never)),
        clock=clock,
        sleep=clock.sleep,
    )


def _never(request: httpx.Request) -> httpx.Response:
    raise AssertionError("X を呼ばない")


def _token_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "token_type": "bearer",
            "access_token": "new-access",
            "refresh_token": "new-refresh",
            "expires_in": 7200,
            "scope": "tweet.read tweet.write users.read offline.access",
        },
    )


def test_valid_token_is_used_without_refresh() -> None:
    store = MemoryTokenStore(Tokens("old-access", "old-refresh", NOW + timedelta(minutes=30)))
    assert _refresher(store).access_token() == "old-access"
    assert store.saved == []


def test_refreshes_when_less_than_five_minutes_left() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return _token_response(request)

    store = MemoryTokenStore(Tokens("old-access", "old-refresh", NOW + timedelta(minutes=4)))
    assert _refresher(store, httpx.MockTransport(handler)).access_token() == "new-access"

    request = sent[0]
    assert str(request.url) == "https://api.x.com/2/oauth2/token"
    assert request.headers["Authorization"].startswith("Basic ")  # Client ID と Secret
    assert parse_qs(request.content.decode()) == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["old-refresh"],
    }
    # 使い捨てなので、新しいリフレッシュトークンで置き換える
    assert store.saved == [Tokens("new-access", "new-refresh", NOW + timedelta(seconds=7200))]
    assert store.lock_until is None


def test_missing_tokens_is_auth_expired() -> None:
    with pytest.raises(XAuthExpiredError):
        _refresher(MemoryTokenStore(None)).access_token()


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, XAuthExpiredError),  # invalid_grant
        (401, XAuthExpiredError),
        (500, XTransientError),
        (429, XTransientError),
    ],
)
def test_refresh_failures_release_the_lock(status: int, error: type[Exception]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "invalid_grant"})

    store = MemoryTokenStore(Tokens("a", "r", NOW))
    with pytest.raises(error) as raised:
        _refresher(store, httpx.MockTransport(handler)).access_token()
    assert type(raised.value) is error
    assert store.released == 1
    assert store.lock_until is None
    assert store.saved == []


def test_network_error_and_bad_body_are_transient() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("つながらない", request=request)

    for handler in (broken, lambda r: httpx.Response(200, json={"access_token": "x"})):
        store = MemoryTokenStore(Tokens("a", "r", NOW))
        with pytest.raises(XTransientError):
            _refresher(store, httpx.MockTransport(handler)).access_token()
        assert store.released == 1


def test_waits_for_other_refresher_and_reads_new_token() -> None:
    store = MemoryTokenStore(
        Tokens("old", "r", NOW),
        lock_until=NOW + timedelta(seconds=30),
        written_by_other=Tokens("fresh", "r2", NOW + timedelta(hours=2)),
    )
    clock = Clock()
    assert _refresher(store, clock=clock).access_token() == "fresh"
    assert clock.now == NOW + timedelta(seconds=1)  # 1秒待って読み直した


def test_gives_up_waiting_after_thirty_seconds() -> None:
    store = MemoryTokenStore(Tokens("old", "r", NOW), lock_until=NOW + timedelta(hours=1))
    clock = Clock()
    with pytest.raises(XTransientError):
        _refresher(store, clock=clock).access_token()
    assert clock.now == NOW + timedelta(seconds=30)


def test_expired_lock_can_be_taken() -> None:
    store = MemoryTokenStore(Tokens("old", "r", NOW), lock_until=NOW - timedelta(seconds=1))
    refresher = _refresher(store, httpx.MockTransport(_token_response))
    assert refresher.access_token() == "new-access"
