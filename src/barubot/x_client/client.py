"""X API(v2)の呼び出し:投稿、返信、ポストの取得、ユーザーのポスト一覧。

認証は OAuth 2.0 のばるぼっとのユーザーのトークン(設計書 v1.1)。
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import httpx

from barubot.x_client.auth import AccessTokenProvider
from barubot.x_client.errors import (
    CREDITS_DEPLETED_TYPE,
    PERMANENT_STATUSES,
    XCreditDepletedError,
    XPermanentError,
    XTransientError,
)

API_BASE = "https://api.x.com/2"
POST_FIELDS = "author_id,conversation_id,created_at,referenced_tweets"
USER_FIELDS = "username,name"
MAX_RESULTS = 100  # ユーザーのポスト一覧の1ページの件数(上限)


@dataclass(frozen=True)
class XPost:
    id: str
    text: str
    author_id: str
    author_username: str | None
    author_display_name: str | None
    conversation_id: str | None
    created_at: datetime | None
    in_reply_to_post_id: str | None
    is_quote: bool
    is_repost: bool


class XClient(Protocol):
    def create_post(self, text: str) -> str:
        """投稿して、作られたポストのIDを返す。"""
        ...

    def reply(self, text: str, in_reply_to_post_id: str) -> str:
        """返信して、作られたポストのIDを返す。"""
        ...

    def get_post(self, post_id: str) -> XPost | None:
        """1件取る。削除済み・見られないときは None。"""
        ...

    def get_user_posts(
        self, user_id: str, since_id: str | None = None, max_pages: int | None = None
    ) -> list[XPost]:
        """ユーザーのポスト(リプライとリポストを除く)を新しい順に。

        `since_id` より新しいものだけを取る。`max_pages` を渡すと、そのページ数で止める。
        """
        ...


def _raise_for_status(response: httpx.Response) -> None:
    if not response.is_error:
        return
    status = response.status_code
    problem_type: object = None
    try:
        body = response.json()
        if isinstance(body, dict):
            problem_type = body.get("type")
    except ValueError:
        pass
    message = f"X API が {status} を返した"
    if status == 402 and problem_type == CREDITS_DEPLETED_TYPE:
        raise XCreditDepletedError(message + "(クレジット不足)", status)
    if status in PERMANENT_STATUSES:
        raise XPermanentError(message, status)
    raise XTransientError(message, status)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _parse_post(data: dict[str, Any], users: dict[str, dict[str, Any]]) -> XPost:
    # 項目名がドキュメントで2通り(referenced_tweets / referenced_posts)なので、どちらも読む
    references = data.get("referenced_tweets") or data.get("referenced_posts") or []
    types = {str(ref.get("type")): str(ref.get("id")) for ref in references}
    author_id = str(data["author_id"])
    author = users.get(author_id, {})
    return XPost(
        id=str(data["id"]),
        text=str(data["text"]),
        author_id=author_id,
        author_username=author.get("username"),
        author_display_name=author.get("name"),
        conversation_id=data.get("conversation_id"),
        created_at=_parse_time(data.get("created_at")),
        in_reply_to_post_id=types.get("replied_to"),
        is_quote="quoted" in types,
        is_repost="retweeted" in types or "reposted" in types,
    )


def _users(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    users = (body.get("includes") or {}).get("users") or []
    return {str(user["id"]): user for user in users}


class XApiClient:
    def __init__(self, tokens: AccessTokenProvider, http: httpx.Client | None = None) -> None:
        self._tokens = tokens
        self._http = http or httpx.Client(timeout=30)

    def _request(
        self, method: str, path: str, *, params: dict[str, str] | None = None, json: object = None
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._tokens.access_token()}"}
        try:
            response = self._http.request(
                method, API_BASE + path, params=params, json=json, headers=headers
            )
        except httpx.HTTPError as error:
            raise XTransientError(f"X API を呼べなかった: {error}") from error
        _raise_for_status(response)
        try:
            body = response.json()
        except ValueError as error:
            raise XTransientError("X API の応答が JSON でない", response.status_code) from error
        if not isinstance(body, dict):
            raise XTransientError("X API の応答の形が違う", response.status_code)
        return body

    def _create(self, payload: dict[str, object]) -> str:
        body = self._request("POST", "/tweets", json=payload)
        try:
            return str(body["data"]["id"])
        except (KeyError, TypeError) as error:
            raise XTransientError("投稿の応答に ID がない") from error

    def create_post(self, text: str) -> str:
        return self._create({"text": text})

    def reply(self, text: str, in_reply_to_post_id: str) -> str:
        return self._create({"text": text, "reply": {"in_reply_to_tweet_id": in_reply_to_post_id}})

    def get_post(self, post_id: str) -> XPost | None:
        params = {
            "tweet.fields": POST_FIELDS,
            "expansions": "author_id",
            "user.fields": USER_FIELDS,
        }
        try:
            body = self._request("GET", f"/tweets/{post_id}", params=params)
        except XPermanentError as error:
            if error.status == 404:
                return None
            raise
        data = body.get("data")
        if not isinstance(data, dict):
            return None  # 200 で data がなく errors だけのとき(削除済みなど)
        return self._parse(data, _users(body))

    def get_user_posts(
        self, user_id: str, since_id: str | None = None, max_pages: int | None = None
    ) -> list[XPost]:
        params = {
            "exclude": "replies,retweets",
            "max_results": str(MAX_RESULTS),
            "tweet.fields": POST_FIELDS,
            "expansions": "author_id",
            "user.fields": USER_FIELDS,
        }
        if since_id is not None:
            params["since_id"] = since_id
        posts: list[XPost] = []
        pages = 0
        while True:
            body = self._request("GET", f"/users/{user_id}/tweets", params=params)
            users = _users(body)
            posts.extend(self._parse(item, users) for item in body.get("data") or [])
            pages += 1
            next_token = (body.get("meta") or {}).get("next_token")
            if not next_token or (max_pages is not None and pages >= max_pages):
                return posts
            params = {**params, "pagination_token": str(next_token)}

    @staticmethod
    def _parse(data: dict[str, Any], users: dict[str, dict[str, Any]]) -> XPost:
        try:
            return _parse_post(data, users)
        except (KeyError, TypeError, ValueError) as error:
            raise XTransientError(f"ポストの形が違う: {error}") from error
