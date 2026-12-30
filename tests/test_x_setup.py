"""x-login と x-webhook。X は httpx の MockTransport、Firestore はエミュレータ。"""

import base64
import hashlib
import json
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from google.cloud import firestore
from typer.testing import CliRunner

from barubot.commands import parts, x_setup
from barubot.commands.cli import app
from barubot.storage.firestore_store import FirestoreStore
from barubot.x_client.oauth import authorize_url, make_pkce
from tests.generation_helpers import NOW

pytestmark = pytest.mark.emulator
runner = CliRunner()


class FakeX:
    """X API の偽物。受けた要求を記録し、登録・購読の状態を持つ。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.webhooks: list[dict[str, Any]] = []
        self.subscriptions: list[dict[str, Any]] = []
        self.token_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        if path == "/2/oauth2/token":
            body = {"access_token": "at", "refresh_token": "rt", "expires_in": 7200}
            return httpx.Response(self.token_status, json=body)
        if path == "/2/webhooks" and method == "GET":
            return httpx.Response(200, json={"data": self.webhooks, "meta": {"result_count": 1}})
        if path == "/2/webhooks" and method == "POST":
            hook = {
                "id": "77",
                "url": json.loads(request.content)["url"],
                "valid": True,
                "created_at": "x",
            }
            self.webhooks.append(hook)
            return httpx.Response(200, json={"data": hook})
        if path == "/2/activity/subscriptions" and method == "GET":
            return httpx.Response(200, json={"data": self.subscriptions})
        if path == "/2/activity/subscriptions" and method == "POST":
            body = json.loads(request.content)
            sub = {"subscription_id": f"s{len(self.subscriptions) + 1}", **body}
            self.subscriptions.append(sub)
            return httpx.Response(200, json={"data": {"subscription": sub}})
        return httpx.Response(404)

    def made(self, method: str, path: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and r.url.path == path]


@pytest.fixture
def fake_x(monkeypatch: pytest.MonkeyPatch) -> FakeX:
    fake = FakeX()
    monkeypatch.setattr(
        x_setup, "make_http", lambda: httpx.Client(transport=httpx.MockTransport(fake))
    )
    monkeypatch.setattr(x_setup, "open_browser", lambda url: True)
    monkeypatch.setattr(x_setup, "now", lambda: NOW)
    for name, value in [
        ("X_CLIENT_ID", "cid"), ("X_CLIENT_SECRET", "csecret"), ("X_BEARER_TOKEN", "app-bearer"),
        ("X_BOT_USER_ID", "900"),
    ]:  # fmt: skip
        monkeypatch.setenv(name, value)
    return fake


@pytest.fixture
def store(firestore_client: firestore.Client, monkeypatch: pytest.MonkeyPatch) -> FirestoreStore:
    fake = FirestoreStore(firestore_client, 90)
    monkeypatch.setattr(parts, "make_firestore_store", lambda: fake)
    return fake


# --- 認可の URL ---


def test_authorize_url_has_pkce_scopes_and_state() -> None:
    pkce = make_pkce()
    url = urlparse(authorize_url("cid", x_setup.REDIRECT_URI, "st", pkce))
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://x.com/i/oauth2/authorize"
    assert query == {
        "response_type": "code",
        "client_id": "cid",
        "redirect_uri": "http://127.0.0.1:8765/callback",
        "scope": "tweet.read tweet.write users.read offline.access",
        "state": "st",
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
    }
    expected = base64.urlsafe_b64encode(hashlib.sha256(pkce.verifier.encode()).digest()).rstrip(
        b"="
    )
    assert pkce.challenge == expected.decode()
    assert 43 <= len(pkce.verifier) <= 128


# --- x-login ---


def _login(monkeypatch: pytest.MonkeyPatch, query: dict[str, str] | None = None) -> Any:
    seen: dict[str, str] = {}

    def opened(url: str) -> bool:
        seen.update({k: v[0] for k, v in parse_qs(urlparse(url).query).items()})
        return True

    def callback() -> dict[str, str]:
        return query if query is not None else {"state": seen["state"], "code": "the-code"}

    monkeypatch.setattr(x_setup, "open_browser", opened)
    monkeypatch.setattr(x_setup, "wait_for_callback", callback)
    return runner.invoke(app, ["x-login"]), seen


def test_x_login_saves_tokens_and_clears_flag(
    fake_x: FakeX, store: FirestoreStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.update_runtime(x_auth_expired=True)
    result, seen = _login(monkeypatch)
    assert result.exit_code == 0, result.output
    tokens = store.load_x_tokens()
    assert tokens is not None
    assert (tokens.access_token, tokens.refresh_token) == ("at", "rt")
    assert tokens.expires_at == NOW + timedelta(seconds=7200)
    assert store.get_runtime().x_auth_expired is False
    [request] = fake_x.made("POST", "/2/oauth2/token")
    form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
    assert form["grant_type"] == "authorization_code" and form["code"] == "the-code"
    assert form["redirect_uri"] == x_setup.REDIRECT_URI
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest())
    assert challenge.rstrip(b"=").decode() == seen["code_challenge"]
    assert request.headers["authorization"] == "Basic " + base64.b64encode(b"cid:csecret").decode()


def test_x_login_stops_on_state_mismatch(
    fake_x: FakeX, store: FirestoreStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _ = _login(monkeypatch, {"state": "違う", "code": "c"})
    assert result.exit_code == 1 and "state が合わない" in result.stderr
    assert fake_x.made("POST", "/2/oauth2/token") == [] and store.load_x_tokens() is None


def test_x_login_token_error(
    fake_x: FakeX, store: FirestoreStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_x.token_status = 400
    result, _ = _login(monkeypatch)
    assert result.exit_code == 1 and "トークンを保存できませんでした" in result.stderr


# --- x-webhook ---


def _logged_in(store: FirestoreStore) -> None:
    store.save_x_tokens("user-token", "rt", NOW + timedelta(days=3650), NOW)


def test_x_webhook_registers_and_subscribes(fake_x: FakeX, store: FirestoreStore) -> None:
    _logged_in(store)
    result = runner.invoke(app, ["x-webhook", "https://receiver.example.run.app/"])
    assert result.exit_code == 0, result.output
    [create] = fake_x.made("POST", "/2/webhooks")
    assert json.loads(create.content) == {"url": "https://receiver.example.run.app/webhook/x"}
    assert create.headers["authorization"] == "Bearer app-bearer"
    subs = fake_x.made("POST", "/2/activity/subscriptions")
    assert sorted(json.loads(r.content)["event_type"] for r in subs) == [
        "post.mention.create",
        "post.reply.create",
    ]
    for request in subs:
        assert json.loads(request.content)["filter"] == {"user_id": "900"}
        assert json.loads(request.content)["webhook_id"] == "77"
        assert request.headers["authorization"] == "Bearer user-token"


def test_x_webhook_skips_existing(fake_x: FakeX, store: FirestoreStore) -> None:
    _logged_in(store)
    url = "https://receiver.example.run.app/webhook/x"
    fake_x.webhooks.append({"id": "77", "url": url, "valid": True})
    fake_x.subscriptions.append(
        {"subscription_id": "s1", "event_type": "post.mention.create", "filter": {"user_id": "900"},
         "webhook_id": "77"}
    )  # fmt: skip
    result = runner.invoke(app, ["x-webhook", "https://receiver.example.run.app"])
    assert result.exit_code == 0, result.output
    assert fake_x.made("POST", "/2/webhooks") == []
    [created] = fake_x.made("POST", "/2/activity/subscriptions")
    assert json.loads(created.content)["event_type"] == "post.reply.create"
    assert (
        "もう登録してあります" in result.stdout
        and "post.mention.create はもうあります" in result.stdout
    )


def test_x_webhook_needs_login(fake_x: FakeX, store: FirestoreStore) -> None:
    result = runner.invoke(app, ["x-webhook", "https://r"])
    assert result.exit_code == 1 and "barubot x-login" in result.stderr
