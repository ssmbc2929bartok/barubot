"""check・learn・add-situations で共通の準備。

本物の部品の組み立て、データの控え(ハッシュ)、AI のすぐ3回の呼び直し、再開時の選択。
"""

import hashlib
import random
from collections.abc import Callable
from datetime import datetime
from typing import NoReturn
from zoneinfo import ZoneInfo

import typer

from barubot.commands import parts
from barubot.generation.errors import GenerationError
from barubot.pipelines.generation_data import Summary, load_generation_data
from barubot.pipelines.generation_flows import GenerationDeps
from barubot.storage.bad_examples import BAD_EXAMPLES_PATH
from barubot.storage.bucket import BucketStore
from barubot.storage.config import load_config
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.paths import repo_root
from barubot.storage.summary_store import read_version

JST = ZoneInfo("Asia/Tokyo")
ATTEMPTS = 3  # 手元のコマンドで AI をすぐ呼び直す回数(最初の1回を含む)


def now() -> datetime:
    """いまの日時(テストで差し替える)。"""
    return datetime.now(JST)


def fail(message: str, error: BaseException) -> NoReturn:
    """日本語の1行(何が起きたか)と、元のエラーを出して終わる。"""
    typer.echo(message, err=True)
    typer.echo(f"  {type(error).__name__}: {error}", err=True)
    raise typer.Exit(1)


class LocalGenerationError(Exception):
    """すぐ3回呼び直しても、AI の呼び出しが失敗したか、JSON が壊れていた。"""


def with_retries[T](call: Callable[[], T]) -> T:
    last: GenerationError | None = None
    for _ in range(ATTEMPTS):
        try:
            return call()
        except GenerationError as error:
            last = error
    raise LocalGenerationError(f"{ATTEMPTS} 回続けて失敗した: {last}") from last


def latest_summary_text(bucket: BucketStore) -> str | None:
    """非公開バケットの最新の要約(なければ None)。"""
    try:
        return read_version(bucket, 0)[1]
    except LookupError:
        return None


def data_hash(bucket: BucketStore) -> str:
    """控えの対象:設定文、data/ のすべての JSON、悪い例のファイル、最新の要約。"""
    root = repo_root()
    digest = hashlib.sha256()
    files = [root / "persona" / "persona.md", *sorted((root / "data").glob("*.json"))]
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    bad = bucket.read_text(BAD_EXAMPLES_PATH) if bucket.exists(BAD_EXAMPLES_PATH) else ""
    digest.update(b"bad_examples\0" + bad.encode() + b"\0")
    digest.update(b"summary\0" + (latest_summary_text(bucket) or "").encode())
    return digest.hexdigest()


def keep_going_after_change() -> bool:
    """中断している間にデータが変わっていたときの選択。続けるなら真。"""
    typer.echo("中断している間に、設定文・回答集・NG話題リストなどが書き換わっています")
    typer.echo("  1. そのまま続ける\n  2. 最初からやり直す")
    while True:
        picked: int = typer.prompt("番号", type=int)
        if picked in (1, 2):
            return picked == 1
        typer.echo("1 か 2 を入れてください")


class LocalParts:
    """手元のコマンドで生成の流れを動かす部品。"""

    def __init__(self) -> None:
        self.bucket = parts.make_bucket()
        self.store: FirestoreStore = parts.make_firestore_store()
        self.generator = parts.make_generator()
        self.embedder = parts.make_embedder()
        self.search = parts.make_vector_search()

    def summary(self) -> Summary | None:
        text = latest_summary_text(self.bucket)
        if text is None:
            return None
        approved = self.store.get_runtime().summary_approved_at is not None
        return Summary(text=text, approved=approved)

    def deps(self, rng: random.Random) -> GenerationDeps:
        return GenerationDeps(
            generator=self.generator,
            embedder=self.embedder,
            search=self.search,
            store=self.store,
            data=load_generation_data(self.bucket),
            config=load_config(),
            rng=rng,
            now=now,
        )


def make_local_parts() -> LocalParts:
    """テストで差し替える。"""
    return LocalParts()
