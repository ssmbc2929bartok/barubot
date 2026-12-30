"""ブログ記事を見出し(h2・h3)ごとに分け、埋め込みを作って `blogChunks` に入れる。

見出しで分ける処理は、T09 の1日1回の取得でも使う。
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from bs4 import BeautifulSoup, Tag

from barubot.pipelines.embedding import embed_in_batches
from barubot.pipelines.progress import Progress, no_progress
from barubot.retrieval.embedder import Embedder
from barubot.storage.blog_source import BlogArticle, BlogSource
from barubot.storage.firestore_models import BlogChunk
from barubot.storage.firestore_store import BlogChunkText

HEADINGS = ("h2", "h3")
# 後ろで改行する要素(段落などの区切りを残すため)
BLOCKS = (
    "p", "div", "li", "blockquote", "pre", "tr", "figcaption", "h1", "h4", "h5", "h6",
    "ul", "ol", "table", "section", "article", "dd", "dt",
)  # fmt: skip
MARKER = "\x00HEADING{}\x00"
MARKER_PATTERN = re.compile(r"\x00HEADING(\d+)\x00")


class BlogChunkWriter(Protocol):
    def replace_blog_chunks(self, chunks: Sequence[BlogChunk]) -> None: ...


class BlogChunkAppender(Protocol):
    def list_blog_chunk_texts(self) -> list[BlogChunkText]: ...

    def add_blog_chunk(self, chunk: BlogChunk) -> str: ...


@dataclass(frozen=True)
class ChunkDraft:
    """埋め込みを作る前の断片。"""

    text: str
    article_url: str
    heading: str
    order: int


def _tidy(text: str) -> str:
    lines = (line.strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def split_article(article: BlogArticle) -> list[ChunkDraft]:
    """見出しごとに分ける。見出しの前の冒頭の文章と、見出しのない記事は、記事のタイトルで1件にする。

    本文が空の区切りは入れない。`order` は記事の中で0からの通し番号。
    """
    soup = BeautifulSoup(article.html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(BLOCKS):
        block.append("\n")
    headings: list[str] = []
    for index, heading in enumerate(soup.find_all(HEADINGS)):
        assert isinstance(heading, Tag)
        headings.append(_tidy(heading.get_text()).replace("\n", " "))
        heading.replace_with(soup.new_string("\n" + MARKER.format(index) + "\n"))

    parts = MARKER_PATTERN.split(soup.get_text())
    # parts = [冒頭, 見出し番号, 本文, 見出し番号, 本文, ...]
    sections = [(article.title, parts[0])]
    sections += [(headings[int(parts[i])], parts[i + 1]) for i in range(1, len(parts), 2)]

    drafts: list[ChunkDraft] = []
    for heading_text, body in sections:
        text = _tidy(body)
        if text:
            drafts.append(ChunkDraft(text, article.url, heading_text or article.title, len(drafts)))
    return drafts


def rebuild_blog_chunks(
    source: BlogSource,
    embedder: Embedder,
    store: BlogChunkWriter,
    progress: Progress = no_progress,
) -> tuple[int, int]:
    """公開中の全記事で `blogChunks` を作り直す。`(記事の数, 断片の数)` を返す。

    記事の取得と埋め込みが済んでから、前の断片をすべて消して書く(途中で失敗しても前の断片が残る)。
    """
    articles = source.list_articles()
    drafts = [draft for article in articles for draft in split_article(article)]
    vectors = embed_in_batches(embedder, [draft.text for draft in drafts], progress)
    store.replace_blog_chunks(
        [
            BlogChunk(
                text=draft.text,
                embedding=vector,
                article_url=draft.article_url,
                heading=draft.heading,
                order=draft.order,
            )
            for draft, vector in zip(drafts, vectors, strict=True)
        ]
    )
    return len(articles), len(drafts)


def add_new_blog_articles(
    source: BlogSource, embedder: Embedder, store: BlogChunkAppender
) -> tuple[int, int]:
    """`blogChunks` にない記事(articleUrl で見分ける)だけを足す。`(記事の数, 断片の数)` を返す。

    1日1回の取得用。更新・削除された記事は反映しない(直すときは `barubot import-blog`)。
    """
    known = {chunk.article_url for chunk in store.list_blog_chunk_texts()}
    articles = [a for a in source.list_articles() if a.url not in known]
    drafts = [draft for article in articles for draft in split_article(article)]
    vectors = embed_in_batches(embedder, [draft.text for draft in drafts])
    for draft, vector in zip(drafts, vectors, strict=True):
        store.add_blog_chunk(
            BlogChunk(
                text=draft.text,
                embedding=vector,
                article_url=draft.article_url,
                heading=draft.heading,
                order=draft.order,
            )
        )
    return len(articles), len(drafts)
