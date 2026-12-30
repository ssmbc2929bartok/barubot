import re
from collections.abc import Sequence
from pathlib import Path

import pytest
from google.api_core.exceptions import ServiceUnavailable
from typer.testing import CliRunner

from barubot.commands import importing, parts
from barubot.commands.cli import app
from barubot.retrieval.embedder import EmbeddingError
from barubot.storage.blog_source import BlogArticle, BlogFetchError
from barubot.storage.config import load_config
from barubot.storage.firestore_models import BlogChunk, PastPost
from tests.archive_zip import make_zip, tweet, ytd
from tests.fakes.bucket import FakeBucket
from tests.fakes.voyage import FakeEmbedder

runner = CliRunner()
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


class Writer:
    def __init__(self, error: Exception | None = None) -> None:
        self.posts: list[tuple[str, PastPost]] = []
        self.chunks: list[BlogChunk] = []
        self.error = error

    def set_past_posts(self, posts: Sequence[tuple[str, PastPost]]) -> None:
        if self.error:
            raise self.error
        self.posts.extend(posts)

    def replace_blog_chunks(self, chunks: Sequence[BlogChunk]) -> None:
        if self.error:
            raise self.error
        self.chunks = list(chunks)


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> Writer:
    writer = Writer()
    monkeypatch.setattr(parts, "make_past_post_writer", lambda: writer)
    monkeypatch.setattr(parts, "make_blog_chunk_writer", lambda: writer)
    return writer


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> FakeEmbedder:
    embedder = FakeEmbedder()
    monkeypatch.setattr(parts, "make_embedder", lambda: embedder)
    return embedder


def _archive(tmp_path: Path) -> Path:
    items = [
        tweet("1", "ふつう &amp; https://t.co/a"),
        tweet("2", "返信", reply_to="1"),
        tweet("3", "RT @a: リポスト"),
        tweet("4", "https://t.co/photo"),
    ]
    return make_zip(tmp_path / "x.zip", {"data/tweets.js": ytd("part0", items)})


def test_help_lists_import_commands() -> None:
    output = ANSI_ESCAPE.sub("", runner.invoke(app, ["--help"]).output)
    for name in ("import-archive", "upload", "import-blog"):
        assert name in output


def test_import_archive(tmp_path: Path, writer: Writer, embedder: FakeEmbedder) -> None:
    result = runner.invoke(app, ["import-archive", str(_archive(tmp_path))])

    assert result.exit_code == 0, result.output
    assert "通常のポスト 1 件(アーカイブの全 4 件から)" in result.stdout
    assert "埋め込み 1/1" in result.stderr
    assert [(i, p.text, p.source) for i, p in writer.posts] == [("1", "ふつう &", "archive")]


def test_import_archive_bad_zip_shows_japanese_line_and_error(tmp_path: Path) -> None:
    path = tmp_path / "x.zip"
    path.write_text("zip ではない")
    result = runner.invoke(app, ["import-archive", str(path)])

    assert result.exit_code == 1
    lines = result.stderr.splitlines()
    assert lines[0] == f"アーカイブを読めませんでした({path})"
    assert lines[1].startswith("  BadZipFile: ")


@pytest.mark.parametrize(
    ("embed_error", "write_error", "message"),
    [
        (EmbeddingError("429"), None, "埋め込みを作れませんでした"),
        (None, ServiceUnavailable("落ちている"), "Firestore に書けませんでした"),  # type: ignore[no-untyped-call]
    ],
)
def test_import_archive_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    embed_error: Exception | None,
    write_error: Exception | None,
    message: str,
) -> None:
    embedder = FakeEmbedder(responses=[embed_error] if embed_error else [])
    monkeypatch.setattr(parts, "make_embedder", lambda: embedder)
    monkeypatch.setattr(parts, "make_past_post_writer", lambda: Writer(write_error))

    result = runner.invoke(app, ["import-archive", str(_archive(tmp_path))])
    assert result.exit_code == 1
    assert message in result.stderr


def test_missing_settings_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: Writer
) -> None:
    monkeypatch.setenv("BARUBOT_ROOT", str(tmp_path))
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    result = runner.invoke(app, ["import-archive", str(_archive(tmp_path))])

    assert result.exit_code == 1
    assert "取り込みの準備ができませんでした" in result.stderr
    assert "VOYAGE_API_KEY" in result.stderr


def test_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bucket = FakeBucket()
    monkeypatch.setattr(parts, "make_bucket", lambda: bucket)
    path = _archive(tmp_path)

    result = runner.invoke(app, ["upload", str(path)])
    assert result.exit_code == 0, result.output
    assert bucket.uploads == {"archive/x.zip": path.read_bytes()}
    assert "archive/x.zip" in result.stdout


def test_upload_missing_file(tmp_path: Path) -> None:
    result = runner.invoke(app, ["upload", str(tmp_path / "ない.zip")])
    assert result.exit_code == 1
    assert result.stderr.splitlines()[0] == "アーカイブが見つかりません"


class Source:
    def __init__(self, result: list[BlogArticle] | Exception) -> None:
        self.result = result

    def list_articles(self) -> list[BlogArticle]:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def blog_url(monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config()
    blog = config.blog.model_copy(update={"base_url": "https://blog.example"})
    monkeypatch.setattr(importing, "load_config", lambda: config.model_copy(update={"blog": blog}))


@pytest.mark.usefixtures("blog_url")
def test_import_blog(
    monkeypatch: pytest.MonkeyPatch, writer: Writer, embedder: FakeEmbedder
) -> None:
    articles = [BlogArticle("題", "https://blog.example/1", "<p>前</p><h2>H</h2><p>後</p>")]
    monkeypatch.setattr(parts, "make_blog_source", lambda: Source(articles))

    result = runner.invoke(app, ["import-blog"])
    assert result.exit_code == 0, result.output
    assert "記事 1 件を見出しごとに分け、blogChunks を 2 件で作り直しました" in result.stdout
    assert [(c.heading, c.text) for c in writer.chunks] == [("題", "前"), ("H", "後")]


@pytest.mark.usefixtures("blog_url")
def test_import_blog_fetch_failure(
    monkeypatch: pytest.MonkeyPatch, writer: Writer, embedder: FakeEmbedder
) -> None:
    monkeypatch.setattr(parts, "make_blog_source", lambda: Source(BlogFetchError("404")))
    result = runner.invoke(app, ["import-blog"])

    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "ブログの記事を取れませんでした(blogChunks は前のままです)",
        "  BlogFetchError: 404",
    ]


def test_import_blog_placeholder_url() -> None:
    # 公開リポジトリの config.toml は [ブログのURL] のまま
    result = runner.invoke(app, ["import-blog"])
    assert result.exit_code == 1
    assert "blog.base_url" in result.stderr
