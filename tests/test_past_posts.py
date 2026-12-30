from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from barubot.pipelines.embedding import batches, embed_in_batches
from barubot.pipelines.past_posts import (
    clean_post_text,
    is_regular_archive_post,
    select_archive_posts,
    store_past_posts,
)
from barubot.retrieval.embedder import EmbeddingError
from barubot.storage.archive import ArchiveTweet
from barubot.storage.firestore_models import PastPost
from tests.fakes.voyage import FakeEmbedder, vector_for

WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _tweet(
    text: str,
    tweet_id: str = "1",
    *,
    reply_to: str | None = None,
    quote: bool = False,
    urls: tuple[str, ...] = (),
) -> ArchiveTweet:
    return ArchiveTweet(tweet_id, text, WHEN, reply_to, quote, urls)


@dataclass
class MemoryWriter:
    written: list[tuple[str, PastPost]] = field(default_factory=list)

    def set_past_posts(self, posts: Sequence[tuple[str, PastPost]]) -> None:
        self.written.extend(posts)


@pytest.mark.parametrize(
    ("tweet", "regular"),
    [
        (_tweet("ふつうのポスト"), True),
        (_tweet("@someone やあ", reply_to="5"), False),  # リプライ
        (_tweet("RT @someone: 元の本文"), False),  # リポスト
        (_tweet("これいい https://t.co/x", quote=True), False),  # 引用(印あり)
        (_tweet("これ https://t.co/x", urls=("https://twitter.com/a/status/123",)), False),
        (_tweet("これ https://t.co/x", urls=("https://x.com/a/status/123?s=20",)), False),
        (_tweet("これ https://t.co/x", urls=("https://mobile.twitter.com/a/status/1",)), False),
        (_tweet("ブログ https://t.co/x", urls=("https://example.com/status/1",)), True),
        (_tweet("@someone で始まるが返信ではない"), True),
        (_tweet("文中の RT @someone は残す"), True),
    ],
)
def test_regular_post(tweet: ArchiveTweet, regular: bool) -> None:
    assert is_regular_archive_post(tweet) is regular


@pytest.mark.parametrize(
    ("text", "cleaned"),
    [
        ("A &amp; B &lt;3 &gt; &quot;x&quot;", 'A & B <3 > "x"'),
        ("写真です https://t.co/AbC123", "写真です"),
        ("前 https://t.co/a1 中 http://t.co/b2 後", "前 中 後"),
        ("一行目\n二行目 https://t.co/zz", "一行目\n二行目"),
        ("https://t.co/onlyurl", ""),
        ("https://example.com は残す", "https://example.com は残す"),
    ],
)
def test_clean_post_text(text: str, cleaned: str) -> None:
    assert clean_post_text(text) == cleaned


def test_select_skips_empty_and_dedupes() -> None:
    tweets = [
        _tweet("ふつう &amp; 本文 https://t.co/a", "1"),
        _tweet("https://t.co/onlyphoto", "2"),  # 整えると空
        _tweet("返信", "3", reply_to="1"),
        _tweet("ふつう &amp; 本文 https://t.co/a", "1"),  # 同じID
    ]
    selected = select_archive_posts(tweets)
    assert [(p.id, p.text, p.posted_at) for p in selected] == [("1", "ふつう & 本文", WHEN)]


def test_store_past_posts_writes_archive_source() -> None:
    posts = select_archive_posts([_tweet("いち", "1"), _tweet("に", "2")])
    writer = MemoryWriter()
    progress: list[tuple[int, int]] = []

    count = store_past_posts(
        posts, "archive", FakeEmbedder(), writer, lambda d, t: progress.append((d, t))
    )
    assert count == 2
    assert writer.written == [
        (
            "1",
            PastPost(text="いち", posted_at=WHEN, embedding=vector_for("いち"), source="archive"),
        ),
        ("2", PastPost(text="に", posted_at=WHEN, embedding=vector_for("に"), source="archive")),
    ]
    assert progress == [(0, 2), (2, 2)]


def test_embedding_failure_writes_nothing() -> None:
    writer = MemoryWriter()
    embedder = FakeEmbedder(responses=[EmbeddingError("失敗")])
    with pytest.raises(EmbeddingError):
        store_past_posts(select_archive_posts([_tweet("いち")]), "archive", embedder, writer)
    assert writer.written == []


def test_batches_respect_count_and_token_limits() -> None:
    assert list(batches(["a"] * 5, max_texts=2, max_tokens=100)) == [["a", "a"], ["a", "a"], ["a"]]
    # 見積もりは1文字1トークン
    assert list(batches(["aaa", "bbb", "cc", "dddddd"], max_texts=10, max_tokens=6)) == [
        ["aaa", "bbb"],
        ["cc"],
        ["dddddd"],
    ]
    assert list(batches(["x" * 10, "y"], max_texts=10, max_tokens=5)) == [["x" * 10], ["y"]]
    assert list(batches([])) == []


def test_embed_in_batches_keeps_order_across_calls() -> None:
    embedder = FakeEmbedder()
    texts = [f"t{i}" for i in range(2500)]
    vectors = embed_in_batches(embedder, texts)
    assert vectors == [vector_for(t) for t in texts]
    assert [len(call[1]) for call in embedder.calls] == [1000, 1000, 500]
    assert all(call[0] == "document" for call in embedder.calls)
