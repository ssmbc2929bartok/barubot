"""X の偽物。メソッドごとに応答の列(値か例外)を仕込み、呼ばれるたびに先頭から返す。

投稿・返信は、列が空なら連番のポストIDを返す。
"""

from dataclasses import dataclass, field
from datetime import datetime

from barubot.x_client.client import XPost


@dataclass
class FakeXClient:
    post_results: list[str | Exception] = field(default_factory=list)
    reply_results: list[str | Exception] = field(default_factory=list)
    get_post_results: list[XPost | Exception | None] = field(default_factory=list)
    user_posts_results: list[list[XPost] | Exception] = field(default_factory=list)
    posts: list[str] = field(default_factory=list)
    replies: list[tuple[str, str]] = field(default_factory=list)
    fetched_post_ids: list[str] = field(default_factory=list)
    user_posts_calls: list[tuple[str, str | None, int | None]] = field(default_factory=list)
    _next_id: int = 1000

    def _new_id(self) -> str:
        self._next_id += 1
        return str(self._next_id)

    def create_post(self, text: str) -> str:
        if self.post_results:
            result = self.post_results.pop(0)
            if isinstance(result, Exception):
                raise result
            self.posts.append(text)
            return result
        self.posts.append(text)
        return self._new_id()

    def reply(self, text: str, in_reply_to_post_id: str) -> str:
        if self.reply_results:
            result = self.reply_results.pop(0)
            if isinstance(result, Exception):
                raise result
            self.replies.append((text, in_reply_to_post_id))
            return result
        self.replies.append((text, in_reply_to_post_id))
        return self._new_id()

    def get_post(self, post_id: str) -> XPost | None:
        self.fetched_post_ids.append(post_id)
        if not self.get_post_results:
            raise AssertionError("FakeXClient.get_post に応答が仕込まれていない")
        result = self.get_post_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def get_user_posts(
        self, user_id: str, since_id: str | None = None, max_pages: int | None = None
    ) -> list[XPost]:
        self.user_posts_calls.append((user_id, since_id, max_pages))
        if not self.user_posts_results:
            return []
        result = self.user_posts_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def make_post(
    post_id: str,
    text: str = "本文",
    *,
    author_id: str = "u1",
    author_username: str | None = "someone",
    author_display_name: str | None = "だれか",
    conversation_id: str | None = None,
    created_at: datetime | None = None,
    in_reply_to_post_id: str | None = None,
    is_quote: bool = False,
    is_repost: bool = False,
) -> XPost:
    """テスト用のポストを作る。"""
    return XPost(
        id=post_id,
        text=text,
        author_id=author_id,
        author_username=author_username,
        author_display_name=author_display_name,
        conversation_id=conversation_id or post_id,
        created_at=created_at,
        in_reply_to_post_id=in_reply_to_post_id,
        is_quote=is_quote,
        is_repost=is_repost,
    )


@dataclass
class FakeAccessToken:
    """アクセストークンの偽物。例外を仕込むと、呼ばれたときに投げる。"""

    token: str = "access-token"
    errors: list[Exception] = field(default_factory=list)

    def access_token(self) -> str:
        if self.errors:
            raise self.errors.pop(0)
        return self.token
