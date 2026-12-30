"""公開中のブログ(WordPress)から、全記事を HTML で取る。

REST API の `/wp-json/wp/v2/posts` を全ページ取る。
`status=publish` の投稿だけで、固定ページは入らない。
"""

import html
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

PER_PAGE = 100  # WordPress の1ページの上限
TAG = re.compile(r"<[^>]+>")


class BlogFetchError(Exception):
    """ブログの記事を取れなかった。"""


@dataclass(frozen=True)
class BlogArticle:
    title: str
    url: str
    html: str


class BlogSource(Protocol):
    def list_articles(self) -> list[BlogArticle]:
        """公開中の全記事。取れなければ BlogFetchError。"""
        ...


def _article(item: dict[str, Any]) -> BlogArticle | None:
    content = item.get("content") or {}
    if content.get("protected"):
        return None  # パスワードつきの記事は本文が取れないので入れない
    title = html.unescape(TAG.sub("", str((item.get("title") or {}).get("rendered", "")))).strip()
    return BlogArticle(title=title, url=str(item["link"]), html=str(content.get("rendered", "")))


class WordPressBlogSource:
    def __init__(self, base_url: str, http: httpx.Client | None = None) -> None:
        self._url = base_url.rstrip("/") + "/wp-json/wp/v2/posts"
        self._http = http or httpx.Client(timeout=30, follow_redirects=True)

    def list_articles(self) -> list[BlogArticle]:
        articles: list[BlogArticle] = []
        page = 1
        while True:
            params = {
                "per_page": str(PER_PAGE),
                "page": str(page),
                "orderby": "date",
                "order": "asc",
                "_fields": "link,title,content",
            }
            try:
                response = self._http.get(self._url, params=params)
                response.raise_for_status()
                items = response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise BlogFetchError(f"{page} ページ目を取れなかった: {error}") from error
            if not isinstance(items, list):
                raise BlogFetchError(f"{page} ページ目の応答が記事の一覧でない")
            try:
                articles.extend(a for a in map(_article, items) if a is not None)
            except (KeyError, TypeError, AttributeError) as error:
                raise BlogFetchError(f"{page} ページ目の記事の形が違う: {error!r}") from error

            total = response.headers.get("X-WP-TotalPages")
            done = page >= int(total) if total and total.isdigit() else len(items) < PER_PAGE
            if done:
                return articles
            page += 1
