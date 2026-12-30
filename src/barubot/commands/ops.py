"""本番を止める・再開する・見る:stop、resume、unblock、status(FR-08、FR-11、FR-12)。"""

import contextlib
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

import typer
from google.api_core.exceptions import AlreadyExists, GoogleAPIError
from google.auth.exceptions import GoogleAuthError

from barubot.commands import parts
from barubot.commands.init import choose, fail
from barubot.pipelines.budget import month_to_date_cost
from barubot.storage.config import load_config
from barubot.storage.summary_store import summary_rate
from barubot.storage.tasks import ReplyTask

JST = ZoneInfo("Asia/Tokyo")
SETUP_ERRORS = (parts.MissingSettingError, GoogleAPIError, GoogleAuthError)


def now() -> datetime:
    return datetime.now(JST)


def stop(
    yes: Annotated[bool, typer.Option("--yes", help="確認をはさまずにすぐ止める")] = False,
) -> None:
    """本番を止める(雑談投稿と返信。届いたメンションはためて、再開後に返信する)。"""
    if not yes and not typer.confirm("本番を止めますか?"):
        typer.echo("止めませんでした")
        return
    try:
        parts.make_firestore_store().update_runtime(stopped=True)
    except SETUP_ERRORS as error:
        fail("本番を止められませんでした", error)
    typer.echo("本番を止めました。再開は barubot resume")


def resume() -> None:
    """本番を再開し、停止中にたまったメンション・リプライを Cloud Tasks に積む。"""
    if not typer.confirm("本番を再開しますか?"):
        typer.echo("再開しませんでした")
        return
    try:
        store = parts.make_firestore_store()
        queue = parts.make_task_queue()
        store.update_runtime(stopped=False)
        pending = store.list_pending_mentions()
        for post_id, mention in pending:
            task = ReplyTask(post_id=post_id, **mention.model_dump())
            # receiver と同じタスク名なので、二重には積まれない
            with contextlib.suppress(AlreadyExists):
                queue.enqueue_reply(task, task_id=post_id)
    except SETUP_ERRORS as error:
        fail(
            "再開できませんでした(停止フラグを下ろせていれば、たまった分の一部は残っています)",
            error,
        )
    typer.echo(f"本番を再開しました。たまっていた {len(pending)} 件を返信に回しました")


def unblock(
    username: Annotated[str | None, typer.Argument(help="解除する相手の@名")] = None,
) -> None:
    """停止を求めた相手を解除する。@名を書かなければ一覧から選ぶ。"""
    try:
        store = parts.make_firestore_store()
        blocked = sorted(store.list_blocked_users(), key=lambda pair: pair[1].created_at)
    except SETUP_ERRORS as error:
        fail("停止を求めた相手を読めませんでした", error)
    if username is not None:
        wanted = username.lstrip("@").lower()
        matches = [(i, u) for i, u in blocked if u.username.lower() == wanted]
        if not matches:
            fail(
                "見つかりません。引数なしで一覧から選んでください",
                LookupError(f"@{username.lstrip('@')}"),
            )
        user_id, user = matches[0]
    else:
        if not blocked:
            typer.echo("停止を求めた相手はいません")
            return
        labels = [f"@{u.username}({u.created_at.astimezone(JST):%Y-%m-%d})" for _, u in blocked]
        picked = choose("解除する相手を選んでください", [*labels, "やめる"])
        if picked == len(blocked):
            typer.echo("解除しませんでした")
            return
        user_id, user = blocked[picked]
    store.delete_blocked_user(user_id)
    typer.echo(f"@{user.username} を解除しました")


def status() -> None:
    """本番の状態を見る。"""
    try:
        store = parts.make_firestore_store()
        runtime = store.get_runtime()
        pending = len(store.list_pending_mentions())
        blocked = len(store.list_blocked_users())
        uncommitted = sum(1 for _, item in store.list_auto_added() if not item.committed)
        cost = month_to_date_cost(store, parts.make_cost_reporter(), now())
    except SETUP_ERRORS as error:
        fail("本番の状態を読めませんでした", error)
    typer.echo(f"状態:{'停止中' if runtime.stopped else '動いている'}")
    if cost.claude_usd is None:
        typer.echo(f"今月の使用額:X ${cost.x_usd:.2f}(Claude の分は取得できなかった)")
    else:
        typer.echo(
            f"今月の使用額:${cost.x_usd + cost.claude_usd:.2f}"
            f"(X ${cost.x_usd:.2f}、Claude ${cost.claude_usd:.2f})"
        )
    typer.echo(f"要約を添える確率:{summary_rate(runtime, load_config().summary.initial_rate)}")
    typer.echo(f"停止中にたまっている件数:{pending}")
    typer.echo(f"停止を求めた相手:{blocked} 人")
    typer.echo(f"未コミットの自動追加:{uncommitted} 件")
    if runtime.x_credit_depleted:
        typer.echo("X のクレジット切れ")
    if runtime.x_auth_expired:
        typer.echo("X の認証切れ。barubot x-login を打つ")
