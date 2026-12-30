"""過去投稿の取り込み:通常のポストを選び、本文を整え、埋め込みを作って `pastPosts` に入れる。

本文の整え方は、T09 の最新ポストの取得でも使う。
"""

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from barubot.pipelines.embedding import embed_in_batches
from barubot.pipelines.progress import Progress, no_progress
from barubot.retrieval.embedder import Embedder
from barubot.storage.archive import ArchiveTweet
from barubot.storage.firestore_models import PastPost

SHORT_URL = re.compile(r"[ \t\u3000]*https?://t\.co/[A-Za-z0-9]+")
STATUS_URL = re.compile(
    r"^https?://(?:www\.|mobile\.)?(?:twitter|x)\.com/(?:i/web/|[^/?#]+/)status(?:es)?/\d+"
)


class PastPostWriter(Protocol):
    def set_past_posts(self, posts: Sequence[tuple[str, PastPost]]) -> None: ...


@dataclass(frozen=True)
class SelectedPost:
    id: str
    text: str
    posted_at: datetime


def clean_post_text(text: str) -> str:
    """HTML の文字参照を戻し、t.co の短縮URLを消す。"""
    return SHORT_URL.sub("", html.unescape(text)).strip()


def is_regular_archive_post(tweet: ArchiveTweet) -> bool:
    """自分のリプライ、リポスト、引用ポストでない。"""
    if tweet.in_reply_to_status_id is not None:
        return False
    if tweet.full_text.startswith("RT @"):
        return False
    is_quote = tweet.is_quote_status or any(STATUS_URL.match(url) for url in tweet.expanded_urls)
    return not is_quote


def select_archive_posts(tweets: Sequence[ArchiveTweet]) -> list[SelectedPost]:
    """通常のポストだけを、本文を整えて返す。整えたあと空になったものは入れない。"""
    selected: dict[str, SelectedPost] = {}
    for tweet in tweets:
        if not is_regular_archive_post(tweet):
            continue
        text = clean_post_text(tweet.full_text)
        if text:
            selected[tweet.id] = SelectedPost(tweet.id, text, tweet.created_at)
    return list(selected.values())


def store_past_posts(
    posts: Sequence[SelectedPost],
    source: Literal["archive", "latest"],
    embedder: Embedder,
    store: PastPostWriter,
    progress: Progress = no_progress,
) -> int:
    """埋め込みを作って書く。同じポストIDは上書きする。書いた件数を返す。"""
    vectors = embed_in_batches(embedder, [post.text for post in posts], progress)
    store.set_past_posts(
        [
            (
                post.id,
                PastPost(text=post.text, posted_at=post.posted_at, embedding=v, source=source),
            )
            for post, v in zip(posts, vectors, strict=True)
        ]
    )
    return len(posts)
