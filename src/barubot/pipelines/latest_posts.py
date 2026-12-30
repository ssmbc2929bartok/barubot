"""本アカウントの最新ポストの取得(poster の `/jobs/fetch-posts` の中身。FR-04)。"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from barubot.pipelines.past_posts import (
    PastPostWriter,
    SelectedPost,
    clean_post_text,
    store_past_posts,
)
from barubot.pipelines.x_flags import FlagStore, call_x
from barubot.retrieval.embedder import Embedder
from barubot.storage.firestore_models import XUsageKind
from barubot.storage.firestore_store import PastPostText
from barubot.x_client.client import XClient, XPost

logger = logging.getLogger(__name__)


class LatestPostStore(FlagStore, PastPostWriter, Protocol):
    def list_recent_past_posts(
        self, limit: int, source: Literal["archive", "latest"] | None = None
    ) -> list[PastPostText]: ...

    def increment_x_usage(self, kind: XUsageKind, now: datetime, count: int = 1) -> None: ...


@dataclass(frozen=True)
class FetchDeps:
    store: LatestPostStore
    x: XClient
    embedder: Embedder
    main_user_id: str
    now: Callable[[], datetime]


def is_regular(post: XPost) -> bool:
    """リプライ・引用・リポストでない(リプライとリポストは X の指定でも除いている)。"""
    return not (post.in_reply_to_post_id or post.is_quote or post.is_repost)


def fetch_latest_posts(deps: FetchDeps) -> int:
    """前回より新しい分だけ取り、`pastPosts` に `latest` として入れる。入れた件数を返す。"""
    store = deps.store
    since_id = store.get_runtime().last_fetched_post_id
    if since_id is None:
        recent = store.list_recent_past_posts(1)
        since_id = recent[0].id if recent else None
    # 初回で過去投稿もなければ、最新の1ページ分だけ
    max_pages = 1 if since_id is None else None
    posts = call_x(store, lambda: deps.x.get_user_posts(deps.main_user_id, since_id, max_pages))
    if not posts:
        return 0
    store.increment_x_usage("reads", deps.now(), len(posts))
    selected = []
    for post in posts:
        text = clean_post_text(post.text)
        if is_regular(post) and text:
            selected.append(SelectedPost(post.id, text, post.created_at or deps.now()))
    written = store_past_posts(selected, "latest", deps.embedder, store) if selected else 0
    newest = max(posts, key=lambda post: int(post.id))
    store.update_runtime(last_fetched_post_id=newest.id)
    logger.info("最新ポストを %s 件取り、%s 件を過去投稿に入れた", len(posts), written)
    return written
