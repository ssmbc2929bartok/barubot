from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest

from barubot.pipelines.blog_chunks import ChunkDraft, rebuild_blog_chunks, split_article
from barubot.retrieval.embedder import EmbeddingError
from barubot.storage.blog_source import BlogArticle, BlogFetchError
from barubot.storage.firestore_models import BlogChunk
from tests.fakes.voyage import FakeEmbedder, vector_for

URL = "https://blog.example/a"


def _split(body: str, title: str = "記事の題") -> list[tuple[str, str, int]]:
    drafts = split_article(BlogArticle(title=title, url=URL, html=body))
    assert all(d.article_url == URL for d in drafts)
    return [(d.heading, d.text, d.order) for d in drafts]


def test_no_heading_is_one_chunk_with_title() -> None:
    body = "<p>一段落目。<a href='x'>リンク</a>の文。</p>\n<p>二段落目<br>改行あり</p>"
    assert _split(body) == [("記事の題", "一段落目。リンクの文。\n二段落目\n改行あり", 0)]


def test_intro_before_heading_is_its_own_chunk() -> None:
    body = "<p>冒頭の文章</p><h2>見出し1</h2><p>本文1</p><h2>見出し2</h2><p>本文2</p>"
    assert _split(body) == [
        ("記事の題", "冒頭の文章", 0),
        ("見出し1", "本文1", 1),
        ("見出し2", "本文2", 2),
    ]


def test_h2_and_h3_mixed_and_nested() -> None:
    body = """
    <h2 class="wp-block-heading">大きな<em>見出し</em></h2>
    <p>本文A</p>
    <div class="wrap"><h3>小さな見出し</h3><ul><li>項目1</li><li>項目2</li></ul></div>
    <h4>h4 は区切らない</h4><p>続き</p>
    <h2>本文のない見出し</h2>
    <h3>最後</h3><p>本文C</p><script>var x = 1;</script>
    """
    assert _split(body) == [
        ("大きな見出し", "本文A", 0),
        ("小さな見出し", "項目1\n項目2\nh4 は区切らない\n続き", 1),
        ("最後", "本文C", 2),
    ]


def test_empty_article_has_no_chunks_and_empty_heading_uses_title() -> None:
    assert _split("<p> </p><figure><img src='a.png'></figure>") == []
    assert _split("<h2></h2><p>本文</p>") == [("記事の題", "本文", 0)]


@dataclass
class FakeBlogSource:
    articles: list[BlogArticle] | Exception

    def list_articles(self) -> list[BlogArticle]:
        if isinstance(self.articles, Exception):
            raise self.articles
        return self.articles


@dataclass
class MemoryChunks:
    chunks: list[BlogChunk] = field(default_factory=list)
    calls: int = 0

    def replace_blog_chunks(self, chunks: Sequence[BlogChunk]) -> None:
        self.calls += 1
        self.chunks = list(chunks)


def test_rebuild_embeds_all_chunks() -> None:
    source = FakeBlogSource(
        [
            BlogArticle("一", "https://b/1", "<p>前</p><h2>H</h2><p>後</p>"),
            BlogArticle("二", "https://b/2", "<p>だけ</p>"),
        ]
    )
    store = MemoryChunks()
    assert rebuild_blog_chunks(source, FakeEmbedder(), store) == (2, 3)
    expected = [
        ("前", "https://b/1", "一", 0),
        ("後", "https://b/1", "H", 1),
        ("だけ", "https://b/2", "二", 0),
    ]
    assert store.chunks == [
        BlogChunk(text=t, embedding=vector_for(t), article_url=u, heading=h, order=o)
        for t, u, h, o in expected
    ]


@pytest.mark.parametrize(
    ("source", "embedder", "error"),
    [
        (FakeBlogSource(BlogFetchError("x")), FakeEmbedder(), BlogFetchError),
        (
            FakeBlogSource([BlogArticle("t", "u", "<p>a</p>")]),
            FakeEmbedder(responses=[EmbeddingError("x")]),
            EmbeddingError,
        ),
    ],
)
def test_failure_before_writing_keeps_old_chunks(
    source: FakeBlogSource, embedder: FakeEmbedder, error: type[Exception]
) -> None:
    store = MemoryChunks()
    with pytest.raises(error):
        rebuild_blog_chunks(source, embedder, store)
    assert store.calls == 0


def test_chunk_draft_is_plain_data() -> None:
    assert ChunkDraft("t", URL, "h", 0).order == 0
