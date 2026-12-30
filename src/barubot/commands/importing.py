"""材料の取り込み:import-archive、upload、import-blog。"""

import zipfile
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError

from barubot.commands import parts
from barubot.pipelines.blog_chunks import rebuild_blog_chunks
from barubot.pipelines.past_posts import select_archive_posts, store_past_posts
from barubot.retrieval.embedder import EmbeddingError
from barubot.storage.archive import ArchiveFormatError, read_archive_tweets
from barubot.storage.blog_source import BlogFetchError
from barubot.storage.config import load_config

ARCHIVE_PREFIX = "archive/"
# Google Cloud(Firestore・Cloud Storage)の失敗
GOOGLE_ERRORS = (GoogleAPIError, GoogleAuthError)

ZipPath = Annotated[Path, typer.Argument(help="X のデータアーカイブの zip のパス")]


def fail(message: str, error: BaseException) -> NoReturn:
    """日本語の1行(何が起きたか)と、元のエラーを出して終わる。"""
    typer.echo(message, err=True)
    typer.echo(f"  {type(error).__name__}: {error}", err=True)
    raise typer.Exit(1)


class LineProgress:
    """`[見出し] 済んだ件数/全体` を1行で書き換えながら出す。"""

    def __init__(self, label: str) -> None:
        self._label = label

    def __call__(self, done: int, total: int) -> None:
        end = "\n" if done >= total else ""
        typer.echo(f"\r{self._label} {done}/{total}{end}", nl=False, err=True)


def import_archive(zip_path: ZipPath) -> None:
    """X のデータアーカイブから通常のポストを抜き出し、pastPosts に入れる。"""
    try:
        tweets = read_archive_tweets(zip_path)
    except (OSError, zipfile.BadZipFile, ArchiveFormatError) as error:
        fail(f"アーカイブを読めませんでした({zip_path})", error)
    posts = select_archive_posts(tweets)
    typer.echo(f"通常のポスト {len(posts)} 件(アーカイブの全 {len(tweets)} 件から)")
    if not posts:
        typer.echo("取り込むポストがありません")
        return
    try:
        embedder = parts.make_embedder()
        writer = parts.make_past_post_writer()
    except (parts.MissingSettingError, *GOOGLE_ERRORS) as error:
        fail("取り込みの準備ができませんでした", error)
    try:
        count = store_past_posts(posts, "archive", embedder, writer, LineProgress("埋め込み"))
    except EmbeddingError as error:
        fail("埋め込みを作れませんでした(Firestore には何も書いていません)", error)
    except GOOGLE_ERRORS as error:
        fail(
            "Firestore に書けませんでした(途中まで書けている場合は、もう一度打つと上書きします)",
            error,
        )
    typer.echo(f"pastPosts に {count} 件を入れました(同じポストIDは上書き)")


def upload(zip_path: ZipPath) -> None:
    """X のデータアーカイブの原本を、非公開バケットの archive/ の下に上げる。"""
    if not zip_path.is_file():
        fail("アーカイブが見つかりません", FileNotFoundError(str(zip_path)))
    destination = ARCHIVE_PREFIX + zip_path.name
    try:
        parts.make_bucket().upload_file(destination, zip_path)
    except (parts.MissingSettingError, OSError, *GOOGLE_ERRORS) as error:
        fail("アーカイブを非公開バケットに上げられませんでした", error)
    typer.echo(f"非公開バケットの {destination} に上げました(同じ名前は上書き)")


def import_blog() -> None:
    """公開中のブログの全記事を見出しごとに分け、blogChunks を全部作り直す。"""
    base_url = load_config().blog.base_url
    if base_url.startswith("["):
        fail(
            "config.toml の blog.base_url を、ブログのURLに書き換えてください",
            ValueError(base_url),
        )
    try:
        source = parts.make_blog_source()
        embedder = parts.make_embedder()
        writer = parts.make_blog_chunk_writer()
    except (parts.MissingSettingError, *GOOGLE_ERRORS) as error:
        fail("取り込みの準備ができませんでした", error)
    typer.echo(f"{base_url} の記事を取っています")
    try:
        articles, chunks = rebuild_blog_chunks(source, embedder, writer, LineProgress("埋め込み"))
    except BlogFetchError as error:
        fail("ブログの記事を取れませんでした(blogChunks は前のままです)", error)
    except EmbeddingError as error:
        fail("埋め込みを作れませんでした(blogChunks は前のままです)", error)
    except GOOGLE_ERRORS as error:
        fail("Firestore の blogChunks を作り直せませんでした(もう一度打ってください)", error)
    typer.echo(f"記事 {articles} 件を見出しごとに分け、blogChunks を {chunks} 件で作り直しました")
