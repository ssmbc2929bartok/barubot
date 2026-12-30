"""Firestore の全コレクションの読み書き。

ばるぼっとの判断(二重防止の分岐、材料選びなど)は持たない。読み書きだけを受け持つ。
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from google.cloud import firestore
from google.cloud.firestore_v1.vector import Vector
from pydantic import TypeAdapter

from barubot.storage.firestore_models import (
    AnswerEmbedding,
    AutoAdded,
    BlockedUser,
    BlogChunk,
    PastPost,
    PendingMention,
    ReplyLog,
    ReplyResult,
    RuntimeSettings,
    StoppedConversation,
    XAuthTokens,
    XUsage,
    XUsageKind,
)

JST = ZoneInfo("Asia/Tokyo")

# コレクション名(設計書 3.)
PAST_POSTS = "pastPosts"
BLOG_CHUNKS = "blogChunks"
ANSWERS = "answers"
REPLY_LOGS = "replyLogs"
PENDING_MENTIONS = "pendingMentions"
BLOCKED_USERS = "blockedUsers"
X_USAGE = "xUsage"
AUTO_ADDED = "autoAdded"
STOPPED_CONVERSATIONS = "stoppedConversations"  # T08 で足した
SETTINGS = "settings"
RUNTIME_DOCUMENT = "runtime"
X_AUTH = "xAuth"
BATCH_SIZE = 500  # Firestore の1回のまとめ書きの上限
X_AUTH_DOCUMENT = "bot"

_AUTO_ADDED_ADAPTER: TypeAdapter[AutoAdded] = TypeAdapter(AutoAdded)


def jst_date(moment: datetime) -> str:
    """日本時間の日付(`xUsage` の文書ID)。"""
    return moment.astimezone(JST).date().isoformat()


def _with_vector(data: dict[str, object]) -> dict[str, object]:
    """`embedding` を Firestore のベクトル型にする(ベクトル検索の対象になる)。"""
    embedding = data["embedding"]
    assert isinstance(embedding, list)
    return {**data, "embedding": Vector(embedding)}


def _without_vector(data: Mapping[str, Any]) -> dict[str, Any]:
    """読んだ `embedding` をふつうの数の並びに戻す。"""
    result = dict(data)
    if isinstance(result.get("embedding"), Vector):
        result["embedding"] = list(result["embedding"])
    return result


@dataclass(frozen=True)
class PastPostText:
    id: str
    text: str
    posted_at: datetime


@dataclass(frozen=True)
class BlogChunkText:
    id: str
    text: str
    heading: str
    article_url: str


class FirestoreStore:
    def __init__(self, client: firestore.Client, reply_log_retention_days: int) -> None:
        self._client = client
        self._retention = timedelta(days=reply_log_retention_days)

    def _doc(self, collection: str, doc_id: str) -> Any:
        return self._client.collection(collection).document(doc_id)

    def _get(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        snapshot = self._doc(collection, doc_id).get()
        if not snapshot.exists:
            return None
        return _without_vector(snapshot.to_dict() or {})

    def _stream(self, collection: str) -> Iterator[tuple[str, dict[str, Any]]]:
        for snapshot in self._client.collection(collection).stream():
            yield snapshot.id, _without_vector(snapshot.to_dict() or {})

    # --- pastPosts ---

    def set_past_post(self, post_id: str, post: PastPost) -> None:
        self._doc(PAST_POSTS, post_id).set(_with_vector(post.to_firestore()))

    def get_past_post(self, post_id: str) -> PastPost | None:
        data = self._get(PAST_POSTS, post_id)
        return None if data is None else PastPost.model_validate(data)

    def list_past_posts(self) -> list[tuple[str, PastPost]]:
        return [(i, PastPost.model_validate(d)) for i, d in self._stream(PAST_POSTS)]

    def delete_past_post(self, post_id: str) -> None:
        self._doc(PAST_POSTS, post_id).delete()

    def list_recent_past_posts(
        self, limit: int, source: Literal["archive", "latest"] | None = None
    ) -> list[PastPostText]:
        """`postedAt` の新しい順に `limit` 件(埋め込みは読まない)。

        `source` を渡すと、その由来だけ(本番では source と postedAt の複合索引が要る)。
        """
        query: Any = self._client.collection(PAST_POSTS)
        if source is not None:
            query = query.where(filter=firestore.FieldFilter("source", "==", source))
        query = query.order_by("postedAt", direction=firestore.Query.DESCENDING).limit(limit)
        query = query.select(["text", "postedAt"])
        return [
            PastPostText(snapshot.id, str(data["text"]), data["postedAt"])
            for snapshot in query.stream()
            if (data := snapshot.to_dict() or {})
        ]

    def list_blog_chunk_texts(self) -> list[BlogChunkText]:
        """`blogChunks` をすべて(埋め込みは読まない)。"""
        query = self._client.collection(BLOG_CHUNKS).select(["text", "heading", "articleUrl"])
        return [
            BlogChunkText(snapshot.id, str(d["text"]), str(d["heading"]), str(d["articleUrl"]))
            for snapshot in query.stream()
            if (d := snapshot.to_dict() or {})
        ]

    def set_past_posts(self, posts: Sequence[tuple[str, PastPost]]) -> None:
        """まとめて書く(同じIDは上書き)。1回のまとめ書きは BATCH_SIZE 件まで。"""
        for start in range(0, len(posts), BATCH_SIZE):
            batch = self._client.batch()
            for post_id, post in posts[start : start + BATCH_SIZE]:
                batch.set(self._doc(PAST_POSTS, post_id), _with_vector(post.to_firestore()))
            batch.commit()

    def iter_past_post_texts_newest_first(self) -> Iterator[str]:
        """本文だけを `postedAt` の新しい順に少しずつ読む(埋め込みは読まない。要約の材料用)。"""
        query = (
            self._client.collection(PAST_POSTS)
            .select(["text", "postedAt"])
            .order_by("postedAt", direction=firestore.Query.DESCENDING)
        )
        for snapshot in query.stream():
            yield str((snapshot.to_dict() or {})["text"])

    # --- blogChunks ---

    def add_blog_chunk(self, chunk: BlogChunk) -> str:
        """IDは自動。作った文書のIDを返す。"""
        ref = self._client.collection(BLOG_CHUNKS).document()
        ref.set(_with_vector(chunk.to_firestore()))
        return str(ref.id)

    def list_blog_chunks(self) -> list[tuple[str, BlogChunk]]:
        return [(i, BlogChunk.model_validate(d)) for i, d in self._stream(BLOG_CHUNKS)]

    def delete_blog_chunk(self, chunk_id: str) -> None:
        self._doc(BLOG_CHUNKS, chunk_id).delete()

    def replace_blog_chunks(self, chunks: Sequence[BlogChunk]) -> None:
        """`blogChunks` をすべて消してから、渡した断片を書く(IDは自動)。"""
        collection = self._client.collection(BLOG_CHUNKS)
        refs = [snapshot.reference for snapshot in collection.select([]).stream()]
        for start in range(0, len(refs), BATCH_SIZE):
            batch = self._client.batch()
            for ref in refs[start : start + BATCH_SIZE]:
                batch.delete(ref)
            batch.commit()
        for start in range(0, len(chunks), BATCH_SIZE):
            batch = self._client.batch()
            for chunk in chunks[start : start + BATCH_SIZE]:
                batch.set(collection.document(), _with_vector(chunk.to_firestore()))
            batch.commit()

    # --- answers(回答集の埋め込み) ---

    def set_answer_embedding(self, answer_id: str, answer: AnswerEmbedding) -> None:
        self._doc(ANSWERS, answer_id).set(_with_vector(answer.to_firestore()))

    def get_answer_embedding(self, answer_id: str) -> AnswerEmbedding | None:
        data = self._get(ANSWERS, answer_id)
        return None if data is None else AnswerEmbedding.model_validate(data)

    def list_answer_embeddings(self) -> list[tuple[str, AnswerEmbedding]]:
        return [(i, AnswerEmbedding.model_validate(d)) for i, d in self._stream(ANSWERS)]

    def delete_answer_embedding(self, answer_id: str) -> None:
        self._doc(ANSWERS, answer_id).delete()

    # --- replyLogs ---

    def create_reply_log(self, post_id: str, now: datetime) -> ReplyLog:
        """`processing` の記録を作る(あれば上書き)。`expireAt` は作成時刻+保存期間。"""
        log = ReplyLog(
            reply_post_id=None,
            created_at=now,
            result="processing",
            expire_at=now + self._retention,
        )
        self._doc(REPLY_LOGS, post_id).set(log.to_firestore())
        return log

    def get_reply_log(self, post_id: str) -> ReplyLog | None:
        data = self._get(REPLY_LOGS, post_id)
        return None if data is None else ReplyLog.model_validate(data)

    def update_reply_result(
        self, post_id: str, result: ReplyResult, reply_post_id: str | None = None
    ) -> None:
        """状態を変える。`reply_post_id` を渡したときだけ返信のIDも書く。"""
        fields: dict[str, object] = {"result": result}
        if reply_post_id is not None:
            fields["replyPostId"] = reply_post_id
        self._doc(REPLY_LOGS, post_id).update(fields)

    # --- pendingMentions ---

    def set_pending_mention(self, post_id: str, mention: PendingMention) -> None:
        self._doc(PENDING_MENTIONS, post_id).set(mention.to_firestore())

    def get_pending_mention(self, post_id: str) -> PendingMention | None:
        data = self._get(PENDING_MENTIONS, post_id)
        return None if data is None else PendingMention.model_validate(data)

    def list_pending_mentions(self) -> list[tuple[str, PendingMention]]:
        return [(i, PendingMention.model_validate(d)) for i, d in self._stream(PENDING_MENTIONS)]

    def delete_pending_mention(self, post_id: str) -> None:
        self._doc(PENDING_MENTIONS, post_id).delete()

    # --- blockedUsers ---

    def set_blocked_user(self, user_id: str, user: BlockedUser) -> None:
        self._doc(BLOCKED_USERS, user_id).set(user.to_firestore())

    def get_blocked_user(self, user_id: str) -> BlockedUser | None:
        data = self._get(BLOCKED_USERS, user_id)
        return None if data is None else BlockedUser.model_validate(data)

    def list_blocked_users(self) -> list[tuple[str, BlockedUser]]:
        return [(i, BlockedUser.model_validate(d)) for i, d in self._stream(BLOCKED_USERS)]

    def delete_blocked_user(self, user_id: str) -> None:
        self._doc(BLOCKED_USERS, user_id).delete()

    # --- xUsage ---

    def increment_x_usage(self, kind: XUsageKind, now: datetime, count: int = 1) -> None:
        """日本時間のその日の回数を足す。Increment なので、同時に走っても数え落とさない。"""
        self._doc(X_USAGE, jst_date(now)).set({kind: firestore.Increment(count)}, merge=True)

    def get_x_usage(self, date: str) -> XUsage:
        """その日の回数。記録がなければ全部 0。"""
        data = self._get(X_USAGE, date)
        return XUsage() if data is None else XUsage.model_validate(data)

    def list_x_usage(self, start_date: str, end_date: str) -> dict[str, XUsage]:
        """`start_date` 以上 `end_date` 以下の日の回数(文書IDは日付なので辞書順で絞れる)。"""
        return {
            doc_id: XUsage.model_validate(data)
            for doc_id, data in self._stream(X_USAGE)
            if start_date <= doc_id <= end_date
        }

    # --- autoAdded ---

    def set_auto_added(self, item_id: str, item: AutoAdded) -> None:
        self._doc(AUTO_ADDED, item_id).set(item.to_firestore())

    def get_auto_added(self, item_id: str) -> AutoAdded | None:
        data = self._get(AUTO_ADDED, item_id)
        return None if data is None else _AUTO_ADDED_ADAPTER.validate_python(data)

    def list_auto_added(self) -> list[tuple[str, AutoAdded]]:
        return [(i, _AUTO_ADDED_ADAPTER.validate_python(d)) for i, d in self._stream(AUTO_ADDED)]

    def mark_auto_added_committed(self, item_id: str) -> None:
        self._doc(AUTO_ADDED, item_id).update({"committed": True})

    def add_auto_added(self, prefix: str, build: Callable[[str], AutoAdded]) -> str:
        """`prefix`(`NG-X-` か `R-X-`)の次の番号で1件書き、その ID を返す。

        次の番号は `autoAdded` の中の同じ接頭辞の最大の番号+1。トランザクションで決めるので、
        同時に2件来ても重ならない。
        """
        collection = self._client.collection(AUTO_ADDED)

        @firestore.transactional
        def add(transaction: firestore.Transaction) -> str:
            numbers = [
                int(doc.id[len(prefix) :])
                for doc in collection.stream(transaction=transaction)
                if doc.id.startswith(prefix) and doc.id[len(prefix) :].isdigit()
            ]
            item_id = f"{prefix}{max(numbers, default=0) + 1:04d}"
            transaction.create(collection.document(item_id), build(item_id).to_firestore())
            return item_id

        return str(add(self._client.transaction()))

    # --- stoppedConversations ---

    def set_stopped_conversation(self, conversation_id: str, item: StoppedConversation) -> None:
        self._doc(STOPPED_CONVERSATIONS, conversation_id).set(item.to_firestore())

    def get_stopped_conversation(self, conversation_id: str) -> StoppedConversation | None:
        data = self._get(STOPPED_CONVERSATIONS, conversation_id)
        return None if data is None else StoppedConversation.model_validate(data)

    # --- settings/runtime ---

    def get_runtime(self) -> RuntimeSettings:
        """本番の設定。文書がなければ全項目 None。"""
        data = self._get(SETTINGS, RUNTIME_DOCUMENT)
        return RuntimeSettings() if data is None else RuntimeSettings.model_validate(data)

    def update_runtime(self, **fields: object) -> None:
        """渡した項目だけを書き換える(snake_case の名前で渡す。ほかの項目は残す)。"""
        unknown = set(fields) - set(RuntimeSettings.model_fields)
        if unknown:
            raise ValueError(f"settings/runtime にない項目: {sorted(unknown)}")
        validated = RuntimeSettings.model_validate(fields)
        data = validated.model_dump(by_alias=True, include=set(fields))
        self._doc(SETTINGS, RUNTIME_DOCUMENT).set(data, merge=True)

    # --- xAuth/bot(X のトークン。x_client の TokenStore を満たす) ---

    def load_x_tokens(self) -> XAuthTokens | None:
        data = self._get(X_AUTH, X_AUTH_DOCUMENT)
        return None if data is None else XAuthTokens.model_validate(data)

    def try_lock_x_token_refresh(self, now: datetime, until: datetime) -> bool:
        """印がないか期限切れのときだけ、印を `until` まで取る。2か所が同時に取ることはない。"""
        ref = self._doc(X_AUTH, X_AUTH_DOCUMENT)

        @firestore.transactional
        def lock(transaction: firestore.Transaction) -> bool:
            snapshot = ref.get(transaction=transaction)
            if not snapshot.exists:
                return False
            current = (snapshot.to_dict() or {}).get("refreshLockUntil")
            if current is not None and current > now:
                return False
            transaction.update(ref, {"refreshLockUntil": until})
            return True

        return bool(lock(self._client.transaction()))

    def save_x_tokens(
        self, access_token: str, refresh_token: str, expires_at: datetime, now: datetime
    ) -> None:
        """新しいトークンを書き、印を外す(`barubot x-login` の保存にも使う)。"""
        tokens = XAuthTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            refresh_lock_until=None,
            updated_at=now,
        )
        self._doc(X_AUTH, X_AUTH_DOCUMENT).set(tokens.to_firestore())

    def release_x_token_lock(self) -> None:
        self._doc(X_AUTH, X_AUTH_DOCUMENT).update({"refreshLockUntil": None})
