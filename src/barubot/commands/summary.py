"""話題の傾向の要約:summary show / approve / redo / upload と summary-rate。"""

import math
from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import typer
from google.cloud import firestore

from barubot.commands import parts
from barubot.commands.importing import GOOGLE_ERRORS, fail
from barubot.generation.claude import ClaudeGenerator, TextGenerator, create_client
from barubot.generation.errors import GenerationError
from barubot.pipelines.summary import NoPastPostsError, create_summary
from barubot.storage.bucket import BucketStore
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.settings import load_settings
from barubot.storage.summary_store import list_versions, read_version, replace_latest

JST = ZoneInfo("Asia/Tokyo")
RETRIES = 3  # AI の呼び出しが失敗したとき、待たずにすぐ呼び直す回数(最初の1回を除く)
# 要約では使わないが、FirestoreStore を作るのに要る値(返信の記録の保存日数)
_UNUSED_RETENTION_DAYS = 1

app = typer.Typer(no_args_is_help=True, help="話題の傾向の要約を見る・直す。")


# --- 本物の部品の組み立て(テストでは差し替える) ---


def _require(*names: str) -> list[str]:
    settings = load_settings()
    values = [getattr(settings, name) for name in names]
    missing = [name.upper() for name, value in zip(names, values, strict=True) if not value]
    if missing:
        raise parts.MissingSettingError(f"private/.env か環境変数に {', '.join(missing)} がない")
    return [str(value) for value in values]


def make_bucket() -> BucketStore:
    return parts.make_bucket()


def make_store() -> FirestoreStore:
    (project,) = _require("gcp_project_id")
    return FirestoreStore(firestore.Client(project=project), _UNUSED_RETENTION_DAYS)


def make_generator() -> TextGenerator:
    (api_key,) = _require("anthropic_api_key")
    return ClaudeGenerator(create_client(api_key))


def now() -> datetime:
    return datetime.now(JST)


def _today() -> date:
    return now().astimezone(JST).date()


SETUP_ERRORS = (parts.MissingSettingError, *GOOGLE_ERRORS)


# --- コマンド ---


@app.command("show")
def show(
    n: Annotated[
        int,
        typer.Argument(min=0, max=2, help="何個前の版か(0が最新。2まで)"),
    ] = 0,
) -> None:
    """要約を見る。本文は標準出力に、作成日は標準エラー出力に出す。"""
    try:
        day, text = read_version(make_bucket(), n)
    except LookupError:
        typer.echo("要約がまだありません" if n == 0 else f"{n} 個前の要約はありません", err=True)
        raise typer.Exit(1) from None
    except (*SETUP_ERRORS, OSError) as error:
        fail("要約を読めませんでした", error)
    typer.echo(f"作成日: {day.isoformat()}", err=True)
    typer.echo(text, nl=not text.endswith("\n"))


@app.command("approve")
def approve() -> None:
    """初回の要約に OK を出す(確認はしない)。"""
    try:
        bucket = make_bucket()
        store = make_store()
        has_summary = bool(list_versions(bucket))
    except (*SETUP_ERRORS, OSError) as error:
        fail("要約を確かめられませんでした", error)
    if not has_summary:
        fail(
            "要約がまだありません(先に barubot summary redo で作ってください)",
            LookupError("summary/ に版がない"),
        )
    try:
        runtime = store.get_runtime()
        if runtime.summary_approved_at is not None:
            fail(
                "すでにOK済みです",
                ValueError(f"summaryApprovedAt={runtime.summary_approved_at.isoformat()}"),
            )
        store.update_runtime(summary_approved_at=now())
    except GOOGLE_ERRORS as error:
        fail("OKにできませんでした(settings/runtime に書けませんでした)", error)
    typer.echo("OKにしました")


def _create_with_retries(order: str | None, store: FirestoreStore) -> str:
    generator = make_generator()
    for attempt in range(RETRIES + 1):
        try:
            return create_summary(order, store, generator)
        except GenerationError:
            if attempt == RETRIES:
                raise
    raise AssertionError("ここには来ない")


@app.command("redo")
def redo(
    order: Annotated[
        str | None, typer.Argument(help="直してほしい点(AI への注文。省略できる)")
    ] = None,
) -> None:
    """要約を AI に作り直させ、最新の版を置き換える(版がなければ初回の要約になる)。"""
    try:
        bucket = make_bucket()
        store = make_store()
        text = _create_with_retries(order, store)
        replace_latest(bucket, text, _today())
    except (GenerationError, NoPastPostsError, *SETUP_ERRORS, OSError) as error:
        fail("要約の作り直しに失敗しました", error)
    typer.echo("作り直しました。`barubot summary show` で確かめてください")


@app.command("upload")
def upload(
    md_path: Annotated[Path, typer.Argument(help="書き直した要約の Markdown のパス")],
) -> None:
    """本人が書き直した要約を上げ、最新の版を置き換える。"""
    try:
        text = md_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        fail(f"要約のファイルを読めませんでした({md_path})", error)
    if not text.strip():
        fail("要約のファイルが空です", ValueError(str(md_path)))
    try:
        replace_latest(make_bucket(), text, _today())
    except (*SETUP_ERRORS, OSError) as error:
        fail("要約を非公開バケットに上げられませんでした", error)
    typer.echo("上げました")


def summary_rate(
    value: Annotated[
        float,
        typer.Argument(min=0, max=1, help="要約を添える確率(0以上1以下の小数。例:0.2)"),
    ],
) -> None:
    """雑談投稿で要約を添える確率を変える。"""
    if math.isnan(value):
        fail("確率は0以上1以下の小数で指定してください", ValueError(str(value)))
    try:
        make_store().update_runtime(summary_rate=value)
    except SETUP_ERRORS as error:
        fail("要約を添える確率を変えられませんでした", error)
    typer.echo(f"要約を添える確率を {value} にしました")
