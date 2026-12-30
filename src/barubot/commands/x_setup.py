"""X の準備:`barubot x-login`(ばるぼっととして認可)と `barubot x-webhook`(Webhook と購読)。"""

import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Annotated
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx
import typer
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError

from barubot.commands import parts
from barubot.commands.init import fail
from barubot.storage.settings import load_settings
from barubot.x_client.auth import XTokenRefresher
from barubot.x_client.errors import XApiError
from barubot.x_client.oauth import authorize_url, exchange_code, make_pkce, make_state
from barubot.x_client.webhooks import EVENT_TYPES, XWebhookAdmin

JST = ZoneInfo("Asia/Tokyo")
CALLBACK_PORT = 8765  # 開発者アプリのコールバック URL に同じ値を登録する(docs/setup.md)
REDIRECT_URI = f"http://127.0.0.1:{CALLBACK_PORT}/callback"
CALLBACK_TIMEOUT_SECONDS = 300
SETUP_ERRORS = (parts.MissingSettingError, GoogleAPIError, GoogleAuthError)


def now() -> datetime:
    return datetime.now(JST)


def make_http() -> httpx.Client:
    return httpx.Client(timeout=30)


def open_browser(url: str) -> bool:
    return webbrowser.open(url)


def wait_for_callback() -> dict[str, str]:
    """`127.0.0.1:[CALLBACK_PORT]/callback` を1回だけ待ち受け、戻ってきたクエリを返す。"""
    received: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            received.update({k: v[0] for k, v in parse_qs(url.query).items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("認可を受け取りました。このウィンドウを閉じてください。".encode())

        def log_message(self, format: str, *args: object) -> None:
            pass

    with HTTPServer(("127.0.0.1", CALLBACK_PORT), Handler) as server:
        server.timeout = CALLBACK_TIMEOUT_SECONDS
        while not received:
            server.handle_request()
            if not received:
                raise TimeoutError(f"{CALLBACK_TIMEOUT_SECONDS} 秒待っても認可が戻ってこなかった")
    return received


def _require(*names: str) -> list[str]:
    settings = load_settings()
    values = [getattr(settings, name) for name in names]
    missing = [n.upper() for n, v in zip(names, values, strict=True) if not v]
    if missing:
        raise parts.MissingSettingError(f"private/.env か環境変数に {', '.join(missing)} がない")
    return [str(v) for v in values]


def x_login() -> None:
    """ブラウザでばるぼっととして X に認可し、トークンを Firestore の xAuth/bot に保存する。"""
    try:
        client_id, client_secret = _require("x_client_id", "x_client_secret")
        store = parts.make_firestore_store()
    except SETUP_ERRORS as error:
        fail("x-login の準備ができませんでした", error)
    pkce, state = make_pkce(), make_state()
    url = authorize_url(client_id, REDIRECT_URI, state, pkce)
    typer.echo(
        "ばるぼっとのアカウントで X にログインした状態で、次の URL を開いて認可してください:"
    )
    typer.echo(url)
    open_browser(url)
    try:
        query = wait_for_callback()
    except (OSError, TimeoutError) as error:
        fail("認可の戻りを受け取れませんでした", error)
    if query.get("state") != state:
        fail(
            "戻ってきた state が合わないので止めました(もう一度打ってください)", ValueError("state")
        )
    if "code" not in query:
        fail("認可されませんでした", ValueError(query.get("error", "code がない")))
    try:
        tokens = exchange_code(
            make_http(), client_id=client_id, client_secret=client_secret,
            code=query["code"], redirect_uri=REDIRECT_URI, pkce=pkce,
        )  # fmt: skip
        moment = now()
        store.save_x_tokens(
            tokens.access_token,
            tokens.refresh_token,
            moment + timedelta(seconds=tokens.expires_in),
            moment,
        )
        store.update_runtime(x_auth_expired=False)
    except (XApiError, *SETUP_ERRORS) as error:
        fail("トークンを保存できませんでした", error)
    typer.echo("ばるぼっとのトークンを保存しました(X の認証切れの印も消しました)")


def x_webhook(
    receiver_url: Annotated[str, typer.Argument(help="receiver の URL(https://…)")],
) -> None:
    """X Activity API の Webhook を登録し、メンションとリプライの購読を作る。"""
    target = receiver_url.rstrip("/") + "/webhook/x"
    try:
        bearer, client_id, client_secret, bot_id = _require(
            "x_bearer_token", "x_client_id", "x_client_secret", "x_bot_user_id"
        )
        store = parts.make_firestore_store()
        admin = XWebhookAdmin(make_http())
        user_token = XTokenRefresher(
            client_id=client_id, client_secret=client_secret, store=store, clock=now,
            http=make_http(),
        ).access_token()  # fmt: skip
    except (XApiError, *SETUP_ERRORS) as error:
        fail("x-webhook の準備ができませんでした(先に barubot x-login を打ちます)", error)
    try:
        webhook = next((w for w in admin.list_webhooks(bearer) if w.url == target), None)
        if webhook is None:
            webhook = admin.create_webhook(bearer, target)
            typer.echo(f"Webhook を登録しました:{webhook.id} {target}")
        else:
            typer.echo(f"Webhook はもう登録してあります:{webhook.id} {target}")
        existing = admin.list_subscriptions(user_token, bot_id)
        for event_type in sorted(EVENT_TYPES):
            if any(
                s.event_type == event_type and s.webhook_id == webhook.id and s.user_id == bot_id
                for s in existing
            ):
                typer.echo(f"購読 {event_type} はもうあります")
                continue
            subscription_id = admin.create_subscription(user_token, event_type, bot_id, webhook.id)
            typer.echo(f"購読 {event_type} を作りました:{subscription_id}")
    except XApiError as error:
        fail("Webhook の登録か購読に失敗しました", error)
