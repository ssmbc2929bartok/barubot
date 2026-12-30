from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone

import pytest
from google.cloud import firestore
from google.cloud.firestore_v1.vector import Vector

from barubot.storage.data_files import Behavior
from barubot.storage.firestore_models import (
    AnswerEmbedding,
    AutoAddedNgTopic,
    AutoAddedRule,
    BlockedUser,
    BlogChunk,
    PastPost,
    PendingMention,
    RuntimeSettings,
    XUsage,
)
from barubot.storage.firestore_store import FirestoreStore, jst_date

pytestmark = pytest.mark.emulator

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 30, 22, 20, tzinfo=JST)
VECTOR = [0.1] * 1024


@pytest.fixture
def store(firestore_client: firestore.Client) -> FirestoreStore:
    return FirestoreStore(firestore_client, reply_log_retention_days=90)


def _raw(client: firestore.Client, collection: str, doc_id: str) -> dict[str, object]:
    snapshot = client.collection(collection).document(doc_id).get()
    assert snapshot.exists
    return snapshot.to_dict() or {}


def test_past_posts(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    post = PastPost(text="こんにちは", posted_at=NOW, embedding=VECTOR, source="archive")
    store.set_past_post("111", post)

    raw = _raw(firestore_client, "pastPosts", "111")
    assert set(raw) == {"text", "postedAt", "embedding", "source"}
    assert isinstance(raw["embedding"], Vector)  # ベクトル検索の対象になる型で書く

    loaded = store.get_past_post("111")
    assert loaded == post
    assert store.list_past_posts() == [("111", post)]
    store.delete_past_post("111")
    assert store.get_past_post("111") is None


def test_blog_chunks(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    chunk = BlogChunk(
        text="本文",
        embedding=VECTOR,
        article_url="https://example.com/a",
        heading="見出し",
        order=0,
    )
    chunk_id = store.add_blog_chunk(chunk)

    raw = _raw(firestore_client, "blogChunks", chunk_id)
    assert set(raw) == {"text", "embedding", "articleUrl", "heading", "order"}
    assert store.list_blog_chunks() == [(chunk_id, chunk)]
    store.delete_blog_chunk(chunk_id)
    assert store.list_blog_chunks() == []


def test_answer_embeddings(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    answer = AnswerEmbedding(embedding=VECTOR, text_hash="abc")
    store.set_answer_embedding("Q-0001", answer)

    assert set(_raw(firestore_client, "answers", "Q-0001")) == {"embedding", "textHash"}
    assert store.get_answer_embedding("Q-0001") == answer
    assert store.list_answer_embeddings() == [("Q-0001", answer)]
    store.delete_answer_embedding("Q-0001")
    assert store.get_answer_embedding("Q-0001") is None


def test_reply_logs(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    created = store.create_reply_log("222", NOW)
    assert created.result == "processing"
    assert created.reply_post_id is None
    # expireAt は作成時刻+保存期間(config.toml の reply_log.retention_days)
    assert created.expire_at == NOW + timedelta(days=90)

    raw = _raw(firestore_client, "replyLogs", "222")
    assert set(raw) == {"replyPostId", "createdAt", "result", "expireAt"}

    store.update_reply_result("222", "posting")
    store.update_reply_result("222", "replied", reply_post_id="333")
    loaded = store.get_reply_log("222")
    assert loaded is not None
    assert loaded.result == "replied"
    assert loaded.reply_post_id == "333"
    assert loaded.expire_at == NOW + timedelta(days=90)
    assert store.get_reply_log("999") is None


def test_reply_log_retention_comes_from_argument(firestore_client: firestore.Client) -> None:
    store = FirestoreStore(firestore_client, reply_log_retention_days=7)
    assert store.create_reply_log("1", NOW).expire_at == NOW + timedelta(days=7)


def test_pending_mentions(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    mention = PendingMention(
        text="@barubot やあ",
        author_id="u1",
        author_username="someone",
        author_display_name="だれか",
        conversation_id="c1",
        in_reply_to_post_id=None,
        received_at=NOW,
    )
    store.set_pending_mention("444", mention)

    assert set(_raw(firestore_client, "pendingMentions", "444")) == {
        "text",
        "authorId",
        "authorUsername",
        "authorDisplayName",
        "conversationId",
        "inReplyToPostId",
        "receivedAt",
    }
    assert store.get_pending_mention("444") == mention
    assert store.list_pending_mentions() == [("444", mention)]
    store.delete_pending_mention("444")
    assert store.get_pending_mention("444") is None


def test_blocked_users(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    user = BlockedUser(username="someone", trigger_post_id="555", created_at=NOW)
    store.set_blocked_user("u1", user)

    assert set(_raw(firestore_client, "blockedUsers", "u1")) == {
        "username",
        "triggerPostId",
        "createdAt",
    }
    assert store.get_blocked_user("u1") == user
    assert store.list_blocked_users() == [("u1", user)]
    store.delete_blocked_user("u1")
    assert store.get_blocked_user("u1") is None


def test_x_usage_uses_jst_date(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    # 日本時間 12/31 0:30 は UTC では 12/30。文書IDは日本時間の日付
    just_after_midnight = datetime(2026, 12, 30, 15, 30, tzinfo=UTC)
    store.increment_x_usage("posts", just_after_midnight)
    store.increment_x_usage("reads", just_after_midnight, count=3)

    assert jst_date(just_after_midnight) == "2026-12-31"
    assert _raw(firestore_client, "xUsage", "2026-12-31") == {"posts": 1, "reads": 3}
    assert store.get_x_usage("2026-12-31") == XUsage(posts=1, reads=3)
    assert store.get_x_usage("2026-12-30") == XUsage()


def test_x_usage_increment_does_not_lose_counts(store: FirestoreStore) -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: store.increment_x_usage("notifications", NOW), range(40)))
    assert store.get_x_usage("2026-12-30").notifications == 40


def test_list_x_usage_by_date_range(store: FirestoreStore) -> None:
    for day in (1, 15, 31):
        store.increment_x_usage("replies", datetime(2026, 12, day, 12, tzinfo=JST))
    store.increment_x_usage("replies", datetime(2027, 1, 1, 12, tzinfo=JST))

    usage = store.list_x_usage("2026-12-01", "2026-12-31")
    assert sorted(usage) == ["2026-12-01", "2026-12-15", "2026-12-31"]


def test_auto_added(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    topic = AutoAddedNgTopic(
        topic="話題",
        description="説明",
        behavior=Behavior(type="none", text=None),
        source="x",
        added_at=NOW,
        memo="",
        enabled=True,
        committed=False,
    )
    rule = AutoAddedRule(
        rule="決まり",
        description="",
        source="x",
        added_at=NOW,
        memo="",
        enabled=True,
        committed=False,
    )
    store.set_auto_added("NG-X-0001", topic)
    store.set_auto_added("R-X-0001", rule)

    raw = _raw(firestore_client, "autoAdded", "NG-X-0001")
    assert raw["addedAt"] is not None
    assert raw["behavior"] == {"type": "none", "text": None}
    assert store.get_auto_added("NG-X-0001") == topic
    assert store.get_auto_added("R-X-0001") == rule

    store.mark_auto_added_committed("R-X-0001")
    assert dict(store.list_auto_added()) == {
        "NG-X-0001": topic,
        "R-X-0001": rule.model_copy(update={"committed": True}),
    }


def test_runtime_settings(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    assert store.get_runtime() == RuntimeSettings()

    store.update_runtime(stopped=True, summary_rate=0.3)
    store.update_runtime(post_count=5, last_fetched_post_id="777")

    assert _raw(firestore_client, "settings", "runtime") == {
        "stopped": True,
        "summaryRate": 0.3,
        "postCount": 5,
        "lastFetchedPostId": "777",
    }
    runtime = store.get_runtime()
    assert runtime.stopped is True
    assert runtime.summary_rate == 0.3
    assert runtime.post_count == 5
    assert runtime.next_call_at is None


def test_runtime_rejects_unknown_or_invalid_fields(store: FirestoreStore) -> None:
    with pytest.raises(ValueError, match="ない項目"):
        store.update_runtime(unknown=1)
    with pytest.raises(ValueError):
        store.update_runtime(summary_rate=1.5)
