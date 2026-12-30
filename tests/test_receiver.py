"""receiver(`/webhook/x`)。キューは偽物、Firestore はエミュレータ。"""

import base64
import hashlib
import hmac
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from google.api_core.exceptions import AlreadyExists
from google.cloud import firestore

from barubot.storage.firestore_store import FirestoreStore, jst_date
from barubot.webhook import receiver
from barubot.webhook.receiver import ReceiveDeps
from barubot.x_client import webhooks
from tests.fakes.tasks import FakeTaskQueue
from tests.generation_helpers import NOW

pytestmark = pytest.mark.emulator
SECRET = "client-secret"
BOT = "900"
TOKEN = "A" * 24 + "b_-9" * 6  # URL-safe Base64 の48文字


def signature(raw: bytes, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode(), raw, hashlib.sha256).digest()
    return "sha256=" + base64.b64encode(digest).decode()


def event(
    event_type: str = "post.mention.create",
    post_id: str = "p1",
    author_id: str = "200",
    **post: Any,
) -> dict[str, Any]:
    payload = {"id": post_id, "text": "@barubot こんにちは", "author_id": author_id, **post}
    return {
        "event_uuid": f"e-{post_id}-{event_type}",
        "event_type": event_type,
        "filter": {"user_id": BOT},
        "payload": payload,
        "includes": {
            "users": [
                {"id": author_id, "username": "someone", "name": "だれか"},
                {"id": BOT, "username": "barubot", "name": "ばるぼっと"},
            ]
        },
    }


@pytest.fixture
def store(firestore_client: firestore.Client) -> FirestoreStore:
    return FirestoreStore(firestore_client, 90)


@pytest.fixture
def queue() -> FakeTaskQueue:
    return FakeTaskQueue()


@pytest.fixture
def client(
    store: FirestoreStore, queue: FakeTaskQueue, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    monkeypatch.setenv("X_CLIENT_SECRET", SECRET)
    monkeypatch.setattr(
        receiver,
        "make_receive_deps",
        lambda: ReceiveDeps(store=store, queue=queue, bot_user_id=BOT, now=lambda: NOW),
    )
    return TestClient(receiver.app)


def post(client: TestClient, body: object, sign: str | None = None) -> int:
    raw = json.dumps(body, ensure_ascii=False).encode()
    headers = {} if sign == "" else {receiver.SIGNATURE_HEADER: sign or signature(raw)}
    return client.post("/webhook/x", content=raw, headers=headers).status_code


def notifications(store: FirestoreStore) -> int:
    return store.get_x_usage(jst_date(NOW)).notifications


# --- CRC ---


def test_crc_response(client: TestClient) -> None:
    response = client.get("/webhook/x", params={"crc_token": TOKEN, "nonce": "n"})
    assert response.status_code == 200
    expected = base64.b64encode(
        hmac.new(SECRET.encode(), TOKEN.encode(), hashlib.sha256).digest()
    ).decode()
    assert response.json() == {"response_token": f"sha256={expected}"}


@pytest.mark.parametrize("token", [None, "short", "A" * 47 + "=", "A" * 49])
def test_crc_rejects_bad_token(client: TestClient, token: str | None) -> None:
    params = {} if token is None else {"crc_token": token}
    assert client.get("/webhook/x", params=params).status_code == 400


# --- 署名 ---


@pytest.mark.parametrize("sign", ["", "sha256=AAAA", signature(b"other")])
def test_bad_signature_is_403(
    client: TestClient,
    store: FirestoreStore,
    queue: FakeTaskQueue,
    sign: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert post(client, {"data": event()}, sign=sign) == 403
    assert queue.enqueued == [] and notifications(store) == 0
    assert "署名が合わない" in caplog.text


def test_signature_uses_raw_body(client: TestClient, queue: FakeTaskQueue) -> None:
    raw = b'{"data":  {"event_type": "post.like.create"}}'  # 空白も含めた生の本文で確かめる
    response = client.post(
        "/webhook/x", content=raw, headers={receiver.SIGNATURE_HEADER: signature(raw)}
    )
    assert response.status_code == 200


# --- 振り分け ---


def test_mention_is_enqueued(
    client: TestClient, store: FirestoreStore, queue: FakeTaskQueue
) -> None:
    assert post(client, {"data": event(conversation_id="c1")}) == 200
    [(task, task_id)] = queue.enqueued
    assert task_id == "p1"
    assert task.model_dump() == {
        "post_id": "p1",
        "text": "@barubot こんにちは",
        "author_id": "200",
        "author_username": "someone",
        "author_display_name": "だれか",
        "conversation_id": "c1",
        "in_reply_to_post_id": None,
        "received_at": NOW,
    }
    assert notifications(store) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"in_reply_to_tweet_id": "b1"},
        {"referenced_tweets": [{"type": "replied_to", "id": "b1"}]},
    ],
)
def test_reply_target(client: TestClient, queue: FakeTaskQueue, fields: dict[str, Any]) -> None:
    post(client, {"data": event("post.reply.create", conversation_id="c1", **fields)})
    assert queue.enqueued[0][0].in_reply_to_post_id == "b1"


def test_other_events_and_own_posts_are_dropped_but_counted(
    client: TestClient, store: FirestoreStore, queue: FakeTaskQueue
) -> None:
    post(client, {"data": event("post.like.create")})
    post(client, {"data": event(author_id=BOT)})
    post(client, {"data": {"event_type": "post.mention.create", "payload": "壊れた形"}})
    assert queue.enqueued == []
    assert notifications(store) == 3


def test_same_post_twice_is_enqueued_once(
    client: TestClient, store: FirestoreStore, queue: FakeTaskQueue
) -> None:
    post(client, {"data": event("post.mention.create")})
    post(client, {"data": event("post.reply.create", in_reply_to_tweet_id="b1")})
    assert len(queue.enqueued) == 1
    assert notifications(store) == 2


def test_already_exists_is_success(
    client: TestClient, queue: FakeTaskQueue, store: FirestoreStore
) -> None:
    queue.errors.append(AlreadyExists("task exists"))  # type: ignore[no-untyped-call]
    assert post(client, {"data": event()}) == 200


def test_stopped_goes_to_pending(
    client: TestClient, store: FirestoreStore, queue: FakeTaskQueue
) -> None:
    store.update_runtime(stopped=True)
    assert post(client, {"data": event(conversation_id="c1")}) == 200
    assert queue.enqueued == []
    pending = store.get_pending_mention("p1")
    assert pending is not None
    assert (pending.author_username, pending.conversation_id, pending.received_at) == (
        "someone",
        "c1",
        NOW,
    )
    assert notifications(store) == 1


def test_queue_failure_is_500(client: TestClient, queue: FakeTaskQueue) -> None:
    queue.errors.append(RuntimeError("Cloud Tasks が落ちた"))
    assert post(client, {"data": event()}) == 500


def test_missing_secret_is_500(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_CLIENT_SECRET", "")
    assert client.get("/webhook/x", params={"crc_token": TOKEN}).status_code == 500


def test_event_types_match_subscriptions() -> None:
    assert receiver.EVENT_TYPES == webhooks.EVENT_TYPES
