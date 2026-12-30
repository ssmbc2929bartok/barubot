"""取り込みの書き込み(エミュレータ)。import-archive の上書き、import-blog の作り直し。"""

from datetime import UTC, datetime

import pytest
from google.cloud import firestore

from barubot.pipelines.blog_chunks import rebuild_blog_chunks
from barubot.pipelines.past_posts import SelectedPost, store_past_posts
from barubot.storage.blog_source import BlogArticle
from barubot.storage.firestore_store import BATCH_SIZE, FirestoreStore
from tests.fakes.voyage import FakeEmbedder

pytestmark = pytest.mark.emulator

WHEN = datetime(2020, 5, 6, 7, 8, tzinfo=UTC)


@pytest.fixture
def store(firestore_client: firestore.Client) -> FirestoreStore:
    return FirestoreStore(firestore_client, reply_log_retention_days=90)


def test_import_archive_twice_overwrites_without_duplicates(store: FirestoreStore) -> None:
    posts = [SelectedPost(str(i), f"本文{i}", WHEN) for i in range(BATCH_SIZE + 5)]
    store_past_posts(posts, "archive", FakeEmbedder(), store)
    changed = [SelectedPost("3", "直した本文", WHEN)]
    store_past_posts(changed, "archive", FakeEmbedder(), store)

    stored = dict(store.list_past_posts())
    assert len(stored) == BATCH_SIZE + 5  # まとめ書きの上限を超えても全部入る
    assert stored["3"].text == "直した本文"
    assert stored["3"].source == "archive"
    assert stored["0"].posted_at == WHEN
    assert len(stored["0"].embedding) == 1024


class Source:
    def __init__(self, articles: list[BlogArticle]) -> None:
        self.articles = articles

    def list_articles(self) -> list[BlogArticle]:
        return self.articles


def test_import_blog_rebuild_leaves_no_old_chunks(store: FirestoreStore) -> None:
    many = [
        BlogArticle(f"題{i}", f"https://b/{i}", f"<p>本文{i}</p>") for i in range(BATCH_SIZE + 3)
    ]
    assert rebuild_blog_chunks(Source(many), FakeEmbedder(), store) == (BATCH_SIZE + 3,) * 2

    # 記事が消え、残った記事も書き換わった
    after = [BlogArticle("新しい題", "https://b/new", "<p>前</p><h3>見出し</h3><p>後</p>")]
    rebuild_blog_chunks(Source(after), FakeEmbedder(), store)

    chunks = sorted((c for _, c in store.list_blog_chunks()), key=lambda c: c.order)
    assert [(c.article_url, c.heading, c.text, c.order) for c in chunks] == [
        ("https://b/new", "新しい題", "前", 0),
        ("https://b/new", "見出し", "後", 1),
    ]

    rebuild_blog_chunks(Source([]), FakeEmbedder(), store)
    assert store.list_blog_chunks() == []
