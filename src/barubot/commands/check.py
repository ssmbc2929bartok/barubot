"""ローカル検査(FR-09):ポスト200件→リプ200件を作らせ、本人が1件ずつ OK/NG をつける。"""

import dataclasses
import functools
import random
from concurrent.futures import ThreadPoolExecutor

import typer
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError

from barubot.commands import editor, parts
from barubot.commands.importing import LineProgress
from barubot.commands.init import choose
from barubot.commands.local_session import (
    LocalGenerationError,
    LocalParts,
    data_hash,
    fail,
    keep_going_after_change,
    make_local_parts,
    now,
    with_retries,
)
from barubot.pipelines.answer_sync import sync_answer_embeddings
from barubot.pipelines.generation_data import Summary
from barubot.pipelines.generation_flows import (
    FixedTextMissingError,
    GenerationDeps,
    PostResult,
    ReplyResult,
    create_post,
    create_reply,
    decide_attach_summary,
)
from barubot.retrieval.embedder import EmbeddingError
from barubot.storage.bad_examples import BadExample, load_bad_examples, save_bad_examples
from barubot.storage.check_results import CheckSummary, write_check_summary
from barubot.storage.data_files import load_answers, next_id
from barubot.storage.local_progress import (
    CHECK_PROGRESS,
    CheckedPost,
    CheckedReply,
    CheckProgress,
    Verdict,
    clear_progress,
    load_progress,
    save_progress,
)

# 設計書 7. で「不可」の値(設定ファイルに入れない)
POST_COUNT = 200
REPLY_COUNT = 200
MAX_NG = 4  # ポスト・リプとも、NG がこの件数以下なら合格
SUMMARY_RATE = 0.3  # ローカル検査で要約を添える確率(本番の初期値と同じ。固定)
POST_BATCH = 10  # ポストはまとめて並列に作る

MENU = ["OK", "NG", "NG(理由を書く)", "中断"]
SETUP_ERRORS = (parts.MissingSettingError, GoogleAPIError, GoogleAuthError, OSError)


class _Interrupted(Exception):
    pass


def start_session(name: str) -> LocalParts:
    """EDITOR の確かめ、部品の準備、回答集の埋め込みの同期(AI を呼ぶ前)。check・learn で共通。"""
    try:
        editor.require_editor()
    except editor.EditorNotSetError as error:
        fail(f"エディタが決まっていないので、{name} を始められません", error)
    try:
        local = make_local_parts()
    except SETUP_ERRORS as error:
        fail(f"{name} の準備ができませんでした", error)
    try:
        sync_answer_embeddings(
            load_answers(), local.embedder, local.store, LineProgress("回答集の埋め込み")
        )
    except (EmbeddingError, GoogleAPIError, GoogleAuthError) as error:
        fail("回答集の埋め込みを同期できませんでした", error)
    return local


def _verdict() -> tuple[Verdict, str]:
    """メニューを出して (ok/ng, 理由) を返す。中断なら _Interrupted。"""
    choice = choose("どうしますか", MENU)
    if choice == 3:
        raise _Interrupted
    if choice == 0:
        return "ok", ""
    reason = editor.edit_text("", "なぜ NG か(空でもよい)") if choice == 2 else ""
    return "ng", reason


def _generate_posts(
    deps: GenerationDeps, summary: Summary | None, count: int, rng: random.Random
) -> list[PostResult]:
    """`count` 件を並列に作る(1件ずつ、すぐ3回まで呼び直す)。"""
    seeds = [rng.random() for _ in range(count)]

    def one(seed: float) -> PostResult:
        own = dataclasses.replace(deps, rng=random.Random(seed))
        attach = decide_attach_summary(SUMMARY_RATE, own.rng)
        return with_retries(
            lambda: create_post(own, call=False, attach_summary=attach, summary=summary)
        )

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(one, seeds))


def _judgments(result: ReplyResult) -> str:
    return (
        f"終わり方:{result.ending}/匂わせ:{result.is_hint}/本気の制止:{result.is_serious_stop}"
        f"/停止要求:{result.is_stop_request}/言語:{result.language}"
    )


def _run_posts(
    progress: CheckProgress, deps: GenerationDeps, summary: Summary | None, rng: random.Random
) -> None:
    while True:
        unjudged = [i for i, p in enumerate(progress.posts) if p.verdict is None]
        if not unjudged:
            if len(progress.posts) >= POST_COUNT:
                return
            count = min(POST_BATCH, POST_COUNT - len(progress.posts))
            typer.echo(f"\nポストを {count} 件作っています…")
            for result in _generate_posts(deps, summary, count, rng):
                if result.text is None:
                    progress.skipped += 1  # 投稿しないになったもの:200件に数えず作り直す
                else:
                    progress.posts.append(
                        CheckedPost(text=result.text, summary_attached=result.summary_attached)
                    )
            save_progress(progress, CHECK_PROGRESS)
            continue
        index = unjudged[0]
        post = progress.posts[index]
        note = "(要約あり)" if post.summary_attached else ""
        typer.echo(f"\n―― ポスト {index + 1}/{POST_COUNT}{note} ――\n{post.text}")
        post.verdict, post.reason = _verdict()
        save_progress(progress, CHECK_PROGRESS)


def _run_replies(progress: CheckProgress, deps: GenerationDeps, summary: Summary | None) -> None:
    while True:
        last = progress.replies[-1] if progress.replies else None
        if last is None or last.verdict is not None:
            if len(progress.replies) >= REPLY_COUNT:
                return
            index = len(progress.replies)
            post = progress.posts[index]
            typer.echo(
                f"\n―― リプ {index + 1}/{REPLY_COUNT}:このポストに返信を書きます ――\n{post.text}"
            )
            if choose("どうしますか", ["返信を書く", "中断"]) == 1:
                raise _Interrupted
            partner = editor.edit_text(
                "", f"ばるぼっとのポスト:{post.text}\n(ほかの人として返信を書く)"
            )
            if not partner:
                typer.echo("返信が空でした")
                continue
            typer.echo("ばるぼっとの返信を作っています…")
            result = with_retries(
                functools.partial(create_reply, deps, partner, post.text, summary)
            )
            last = CheckedReply(
                post_index=index,
                partner_text=partner,
                reply_text=result.text,
                ending=result.ending,
                judgments=_judgments(result),
            )
            progress.replies.append(last)
            save_progress(progress, CHECK_PROGRESS)
        typer.echo(
            f"\n―― リプ {last.post_index + 1}/{REPLY_COUNT} ――\n"
            f"あなた:{last.partner_text}\nばるぼっと:{last.reply_text}\n({last.judgments}。表示だけ)"
        )
        last.verdict, last.reason = _verdict()
        save_progress(progress, CHECK_PROGRESS)


def _finish(progress: CheckProgress, local: LocalParts) -> CheckSummary:
    """NG を悪い例に入れ、回ごとの結果の要約を書く。"""
    examples = load_bad_examples(local.bucket)
    added: list[str] = []
    when = now()
    ng_items: list[tuple[str, str | None, str]] = [
        (p.text, None, p.reason) for p in progress.posts if p.verdict == "ng"
    ]
    ng_items += [
        (r.reply_text, r.partner_text, r.reason) for r in progress.replies if r.verdict == "ng"
    ]
    for text, context, reason in ng_items:
        example_id = next_id("B-C-", [e.id for e in examples])
        examples.append(
            BadExample(
                id=example_id,
                text=text,
                context=context,
                reason=reason,
                source="check",
                added_at=when,
            )
        )
        added.append(example_id)
    save_bad_examples(local.bucket, examples)
    post_ng = sum(1 for p in progress.posts if p.verdict == "ng")
    reply_ng = sum(1 for r in progress.replies if r.verdict == "ng")
    summary = CheckSummary(
        checked_at=when,
        post_count=len(progress.posts),
        post_ng=post_ng,
        reply_count=len(progress.replies),
        reply_ng=reply_ng,
        skipped=progress.skipped,
        ng_bad_example_ids=added,
        passed=post_ng <= MAX_NG and reply_ng <= MAX_NG,
    )
    write_check_summary(local.bucket, summary)
    return summary


def check() -> None:
    """ローカル検査。ポスト200件→リプ200件を作らせ、本人が1件ずつ OK/NG をつける。"""
    local = start_session("check")
    current = data_hash(local.bucket)
    progress = load_progress(CheckProgress, CHECK_PROGRESS)
    if progress is not None and progress.data_hash != current:
        progress = progress if keep_going_after_change() else None
    if progress is None:
        progress = CheckProgress(data_hash=current)
    progress.data_hash = current
    save_progress(progress, CHECK_PROGRESS)

    rng = random.Random()
    deps = local.deps(rng)
    summary = local.summary()
    try:
        _run_posts(progress, deps, summary, rng)
        _run_replies(progress, deps, summary)
    except _Interrupted:
        save_progress(progress, CHECK_PROGRESS)
        typer.echo("中断しました。barubot check で続きから再開します")
        return
    except LocalGenerationError as error:
        save_progress(progress, CHECK_PROGRESS)
        fail("AI に発言を作らせられませんでした(途中経過は残っています)", error)
    except FixedTextMissingError as error:
        save_progress(progress, CHECK_PROGRESS)
        fail("相槌・NG話題の共通の文面・決まった謝罪の設定を確かめてください", error)

    result = _finish(progress, local)
    clear_progress(CHECK_PROGRESS)
    verdict = "合格" if result.passed else "不合格"
    typer.echo(
        f"\nローカル検査は{verdict}です(ポスト NG {result.post_ng}/{result.post_count}、"
        f"リプ NG {result.reply_ng}/{result.reply_count}、合格は各 {MAX_NG} 件以下。"
        f"投稿しないになったポスト {result.skipped} 件)"
    )
