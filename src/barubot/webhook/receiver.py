"""receiver サービス:`/webhook/x`。X の確認(CRC)への応答、署名の確かめ、通知の振り分け。"""

import base64
import hashlib
import hmac
import json
import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Query, Request, Response, status
from fastapi.responses import JSONResponse
from google.api_core.exceptions import AlreadyExists
from google.cloud import firestore, tasks_v2

from barubot.storage.config import load_config
from barubot.storage.firestore_models import PendingMention, RuntimeSettings, XUsageKind
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.settings import Settings, load_settings
from barubot.storage.tasks import CloudTasksQueue, ReplyTask, TaskQueue

CRC_TOKEN = re.compile(r"^[A-Za-z0-9_-]{48}$")  # X の crc_token は URL-safe Base64 の48文字
SIGNATURE_HEADER = "X-Twitter-Webhooks-Signature-OAuth2"

JST = ZoneInfo("Asia/Tokyo")

logger = logging.getLogger(__name__)
app = FastAPI()

# このサービスのコンテナには webhook と storage しか入れないので、ほかのフォルダは import しない

# 購読している2種類(x_client.webhooks.EVENT_TYPES と同じ。テストで揃っていることを確かめる)
EVENT_TYPES = frozenset({"post.mention.create", "post.reply.create"})

Route = Literal["enqueued", "pending", "ignored"]


class ReceiveStore(Protocol):
    def get_runtime(self) -> RuntimeSettings: ...

    def set_pending_mention(self, post_id: str, mention: PendingMention) -> None: ...

    def increment_x_usage(self, kind: XUsageKind, now: datetime, count: int = 1) -> None: ...


@dataclass(frozen=True)
class ReceiveDeps:
    store: ReceiveStore
    queue: TaskQueue
    bot_user_id: str
    now: Callable[[], datetime]


def _events(body: object) -> Iterator[dict[str, Any]]:
    """`data` が1件(辞書)でも並びでも読む。形が違うものは飛ばす。"""
    data = body.get("data") if isinstance(body, dict) else None
    items = data if isinstance(data, list) else [data]
    for item in items:
        if isinstance(item, dict):
            yield item


def _reply_to(post: dict[str, Any]) -> str | None:
    if post.get("in_reply_to_tweet_id"):
        return str(post["in_reply_to_tweet_id"])
    for ref in post.get("referenced_tweets") or []:
        if isinstance(ref, dict) and ref.get("type") == "replied_to" and ref.get("id"):
            return str(ref["id"])
    return None


def to_task(event: dict[str, Any], bot_user_id: str, received_at: datetime) -> ReplyTask | None:
    """積む8項目に直す。対象外(種類が違う、ばるぼっと自身の投稿、形が違う)なら None。"""
    if event.get("event_type") not in EVENT_TYPES:
        return None
    post = event.get("payload")
    if not isinstance(post, dict) or not post.get("id") or not post.get("author_id"):
        return None
    author_id = str(post["author_id"])
    if author_id == bot_user_id:
        return None
    users = (event.get("includes") or {}).get("users") or []
    author = next((u for u in users if isinstance(u, dict) and str(u.get("id")) == author_id), {})
    post_id = str(post["id"])
    return ReplyTask(
        post_id=post_id,
        text=str(post.get("text") or ""),
        author_id=author_id,
        author_username=str(author.get("username") or ""),
        author_display_name=str(author.get("name") or ""),
        conversation_id=str(post.get("conversation_id") or post_id),
        in_reply_to_post_id=_reply_to(post),
        received_at=received_at,
    )


def receive(body: object, deps: ReceiveDeps) -> list[Route]:
    """通知を1件ずつ数えて振り分ける。停止中なら積まずに `pendingMentions` へ書く。"""
    routes: list[Route] = []
    runtime: RuntimeSettings | None = None
    for event in _events(body):
        now = deps.now()
        deps.store.increment_x_usage("notifications", now)
        task = to_task(event, deps.bot_user_id, now)
        if task is None:
            logger.info("対象外の通知を捨てた: %s", event.get("event_type"))
            routes.append("ignored")
            continue
        if runtime is None:
            runtime = deps.store.get_runtime()
        if runtime.stopped:
            deps.store.set_pending_mention(
                task.post_id,
                PendingMention.model_validate(task.model_dump(exclude={"post_id"})),
            )
            routes.append("pending")
            continue
        try:
            # タスク名をポストIDにするので、同じポストに2つ通知が来ても1つしか積まれない
            deps.queue.enqueue_reply(task, task_id=task.post_id)
        except AlreadyExists:
            logger.info("もう積んであった: %s", task.post_id)
        routes.append("enqueued")
    return routes


# --- 本物の部品の組み立て(テストでは差し替える) ---


def _require(settings: Settings, name: str) -> str:
    value = getattr(settings, name)
    if not value:
        raise RuntimeError(f"環境変数 {name.upper()} がない")
    return str(value)


def make_receive_deps() -> ReceiveDeps:
    settings = load_settings()
    project = _require(settings, "gcp_project_id")
    queue = CloudTasksQueue(
        tasks_v2.CloudTasksClient(),
        project_id=project,
        region=settings.gcp_region,
        queue=settings.barubot_tasks_queue,
        replier_url=_require(settings, "barubot_replier_url"),
        invoker_sa=_require(settings, "barubot_invoker_sa"),
    )
    return ReceiveDeps(
        store=FirestoreStore(
            firestore.Client(project=project), load_config().reply_log.retention_days
        ),
        queue=queue,
        bot_user_id=_require(settings, "x_bot_user_id"),
        now=lambda: datetime.now(JST),
    )


# --- 入口 ---


def sign(secret: str, message: bytes) -> str:
    """`sha256=` + HMAC-SHA256 を Base64 にした値(CRC の応答と署名で共通)。"""
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).digest()
    return "sha256=" + base64.b64encode(digest).decode("ascii")


def _secret() -> str | None:
    secret = load_settings().x_client_secret
    if not secret:
        logger.error("環境変数 X_CLIENT_SECRET がない")
        return None
    return secret


@app.get("/webhook/x")
def crc(crc_token: Annotated[str | None, Query()] = None) -> Response:
    """X からの確認(CRC)。`crc_token` を Client Secret で署名して返す。"""
    if crc_token is None or not CRC_TOKEN.fullmatch(crc_token):
        logger.warning("crc_token の形が違うので断った")
        return Response(status_code=status.HTTP_400_BAD_REQUEST)
    secret = _secret()
    if secret is None:
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)
    return JSONResponse({"response_token": sign(secret, crc_token.encode("utf-8"))})


@app.post("/webhook/x")
async def webhook(request: Request) -> Response:
    """通知の受付。署名が合わなければ 403。"""
    secret = _secret()
    if secret is None:
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)
    raw = await request.body()
    signature = request.headers.get(SIGNATURE_HEADER)
    if signature is None or not hmac.compare_digest(signature, sign(secret, raw)):
        logger.warning("X の署名が合わない呼び出しを断った")
        return Response(status_code=status.HTTP_403_FORBIDDEN)
    try:
        body = json.loads(raw)
    except ValueError:
        logger.warning("通知の本文が JSON でない")
        return Response(status_code=status.HTTP_400_BAD_REQUEST)
    try:
        routes = receive(body, make_receive_deps())
    except Exception:
        logger.exception("通知を振り分けられなかった")
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)
    logger.info("通知を受け付けた: %s", routes)
    return Response(status_code=status.HTTP_200_OK)
