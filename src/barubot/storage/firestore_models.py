"""Firestore の文書の形(設計書 3. の表)。

Firestore の項目名は camelCase、Python 側は snake_case。pydantic の別名で変換する。
文書のIDは項目に入れず、読み書きの関数の引数で渡す。
"""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from barubot.storage.data_files import Behavior

NonEmptyStr = Annotated[str, Field(min_length=1)]


class _Document(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    def to_firestore(self) -> dict[str, object]:
        """Firestore に書く辞書(camelCase のキー)。"""
        return self.model_dump(by_alias=True)


class PastPost(_Document):
    """`pastPosts`。文書のIDはポストID。"""

    text: str
    posted_at: AwareDatetime
    embedding: list[float]
    source: Literal["archive", "latest"]


class BlogChunk(_Document):
    """`blogChunks`。文書のIDは自動。"""

    text: str
    embedding: list[float]
    article_url: NonEmptyStr
    heading: str
    order: Annotated[int, Field(ge=0)]


class AnswerEmbedding(_Document):
    """`answers`。文書のIDは回答集のID(例:`Q-0001`)。回答の本文は置かない。"""

    embedding: list[float]
    text_hash: NonEmptyStr


ReplyResult = Literal["processing", "posting", "replied", "gaveUp"]


class ReplyLog(_Document):
    """`replyLogs`。文書のIDは相手のポストID。90日で消す(`expireAt` に TTL をかける)。"""

    reply_post_id: str | None
    created_at: AwareDatetime
    result: ReplyResult
    expire_at: AwareDatetime


class PendingMention(_Document):
    """`pendingMentions`。文書のIDは相手のポストID。Cloud Tasks に積む項目と揃える。"""

    text: str
    author_id: NonEmptyStr
    author_username: str
    author_display_name: str
    conversation_id: str
    in_reply_to_post_id: str | None
    received_at: AwareDatetime


class BlockedUser(_Document):
    """`blockedUsers`。文書のIDはユーザーID。"""

    username: str
    trigger_post_id: NonEmptyStr
    created_at: AwareDatetime


class StoppedConversation(_Document):
    """`stoppedConversations`(T08 で足した)。文書のIDは会話のID。消さずに残す。"""

    trigger_post_id: NonEmptyStr
    created_at: AwareDatetime


XUsageKind = Literal["posts", "replies", "notifications", "reads"]


class XUsage(_Document):
    """`xUsage`。文書のIDは日本時間の日付(例:`2026-12-13`)。"""

    posts: int = 0
    replies: int = 0
    notifications: int = 0
    reads: int = 0


class AutoAddedNgTopic(_Document):
    """`autoAdded` のうちNG話題。文書のIDは `NG-X-0001` の形。"""

    topic: NonEmptyStr
    description: str
    behavior: Behavior
    source: Literal["x"]
    added_at: AwareDatetime
    memo: str
    enabled: bool
    committed: bool


class AutoAddedRule(_Document):
    """`autoAdded` のうち決まりごと。文書のIDは `R-X-0001` の形。"""

    rule: NonEmptyStr
    description: str
    source: Literal["x"]
    added_at: AwareDatetime
    memo: str
    enabled: bool
    committed: bool


AutoAdded = AutoAddedNgTopic | AutoAddedRule


class RuntimeSettings(_Document):
    """`settings/runtime`。項目はどれも、まだ書かれていなければ None。"""

    stopped: bool | None = None
    summary_rate: Annotated[float, Field(ge=0, le=1)] | None = None
    post_count: Annotated[int, Field(ge=0)] | None = None
    next_call_at: Annotated[int, Field(ge=0)] | None = None
    last_post_schedule_time: str | None = None
    summary_approved_at: AwareDatetime | None = None
    last_fetched_post_id: str | None = None
    x_auth_expired: bool | None = None  # Xの認証切れの印(設計書 v1.1)
    x_credit_depleted: bool | None = None  # Xのクレジット切れの印(T08 で決めた名前)


class XAuthTokens(_Document):
    """`xAuth/bot`。X の OAuth 2.0 のトークン(設計書 v1.1)。"""

    access_token: NonEmptyStr
    refresh_token: NonEmptyStr
    expires_at: AwareDatetime
    refresh_lock_until: AwareDatetime | None
    updated_at: AwareDatetime
