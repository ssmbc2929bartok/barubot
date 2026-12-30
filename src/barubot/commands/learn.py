"""自己学習(FR-10)と、シチュエーションの追加(add-situations)。"""

import functools
import random
from typing import Annotated

import typer

from barubot.commands import editor, parts
from barubot.commands.check import SETUP_ERRORS, start_session
from barubot.commands.init import choose, present_situation, settle_category
from barubot.commands.local_session import (
    LocalGenerationError,
    data_hash,
    fail,
    keep_going_after_change,
    now,
    with_retries,
)
from barubot.pipelines.generation_flows import FixedTextMissingError, create_reply
from barubot.pipelines.init_flow import InitGenerationError, generate_situations
from barubot.storage.bad_examples import BadExample, load_bad_examples, save_bad_examples
from barubot.storage.check_results import latest_check_summary
from barubot.storage.config import load_config
from barubot.storage.data_files import (
    Answer,
    append_answer,
    load_answers,
    load_categories,
    next_id,
)
from barubot.storage.init_progress import PendingSituation
from barubot.storage.local_progress import (
    LEARN_PROGRESS,
    LearnItem,
    LearnProgress,
    clear_progress,
    load_progress,
    save_progress,
)
from barubot.storage.persona import load_persona

MENU = ["OK", "書き直す", "NG", "NG(理由を書く)", "中断"]


def _categories() -> list[str]:
    names = [category.name for category in load_categories()]
    if not names:
        fail(
            "分類の一覧がありません。先に barubot init で作ってください",
            FileNotFoundError("data/categories.json が空"),
        )
    return names


def _add_learned(item: LearnItem, text: str) -> str:
    answers = load_answers()
    answer_id = next_id("Q-X-", (a.id for a in answers))
    append_answer(
        Answer(
            id=answer_id,
            situation=item.situation,
            answer=text,
            is_ng=False,
            source="learn",
            answered_at=now(),
            memo="",
            category=item.category,
        )
    )
    return answer_id


def learn() -> None:
    """自己学習。100件の出題と回答をばるぼっとに作らせ、本人が1件ずつ確かめる。"""
    local = start_session("learn")
    categories = _categories()
    current = data_hash(local.bucket)
    progress = load_progress(LearnProgress, LEARN_PROGRESS)
    if progress is not None and progress.data_hash != current:
        progress = progress if keep_going_after_change() else None
    if progress is None:
        progress = LearnProgress(data_hash=current)
    progress.data_hash = current
    save_progress(progress, LEARN_PROGRESS)

    batch_size = load_config().learn.batch_size
    persona = load_persona()
    deps = local.deps(random.Random())
    summary = local.summary()
    while progress.done < batch_size:
        if not progress.pending:
            count = min(load_config().init.batch_size, batch_size - progress.done)
            typer.echo(f"\n次の {count} 件の出題を AI に作らせています…")
            try:
                items = generate_situations(
                    local.generator, persona, categories, load_answers(), count
                )
            except InitGenerationError as error:
                save_progress(progress, LEARN_PROGRESS)
                fail("出題を AI に作らせられませんでした(途中経過は残っています)", error)
            progress.pending = [LearnItem.model_validate(i.model_dump()) for i in items]
            save_progress(progress, LEARN_PROGRESS)

        item = progress.pending[0]
        typer.echo(f"\n―― {progress.done + 1}/{batch_size} ――")
        situation = PendingSituation(situation=item.situation, category=item.category, aim=item.aim)
        category = settle_category(situation, categories)
        if category != item.category:
            item.category = category
            save_progress(progress, LEARN_PROGRESS)
        if item.reply_text is None:
            typer.echo("ばるぼっとの回答を作っています…")
            try:
                result = with_retries(
                    functools.partial(create_reply, deps, item.situation, None, summary)
                )
            except (LocalGenerationError, FixedTextMissingError) as error:
                save_progress(progress, LEARN_PROGRESS)
                fail("ばるぼっとの回答を作らせられませんでした(途中経過は残っています)", error)
            item.reply_text = result.text
            save_progress(progress, LEARN_PROGRESS)

        typer.echo(f"分類:{item.category}\nシチュエーション:{item.situation}")
        typer.echo(f"ばるぼっと:{item.reply_text}")
        while True:
            choice = choose("どうしますか", MENU)
            if choice == 4:
                save_progress(progress, LEARN_PROGRESS)
                typer.echo("中断しました。barubot learn で続きから再開します")
                return
            if choice == 0:
                typer.echo(f"{_add_learned(item, item.reply_text)} を回答集に足しました")
                break
            if choice == 1:
                text = editor.edit_text(item.reply_text, "書き直した文が手本として回答集に入ります")
                if not text:
                    typer.echo("空でした。もう一度選んでください")
                    continue
                typer.echo(f"{_add_learned(item, text)} を回答集に足しました(書き直し)")
                break
            reason = editor.edit_text("", "なぜ NG か(空でもよい)") if choice == 3 else ""
            examples = load_bad_examples(local.bucket)
            example_id = next_id("B-L-", (e.id for e in examples))
            examples.append(
                BadExample(
                    id=example_id,
                    text=item.reply_text,
                    context=item.situation,
                    reason=reason,
                    source="learn",
                    added_at=now(),
                )
            )
            save_bad_examples(local.bucket, examples)
            typer.echo(f"{example_id} を悪い例に入れました")
            break
        progress.pending.pop(0)
        progress.done += 1
        progress.data_hash = data_hash(local.bucket)  # 自分で書いた分は「変わった」に数えない
        save_progress(progress, LEARN_PROGRESS)

    clear_progress(LEARN_PROGRESS)
    typer.echo(f"\n自己学習の {batch_size} 件が終わりました")


def add_situations(
    count: Annotated[int | None, typer.Argument(help="足すシチュエーションの件数")] = None,
    from_ng: Annotated[
        bool, typer.Option("--from-ng", help="ローカル検査で NG にした発言の弱点を補う")
    ] = False,
) -> None:
    """シチュエーションを追加して、init と同じ要領で答える。"""
    if count is None or count <= 0:
        fail(
            "件数を書いてください(例:barubot add-situations 20)",
            ValueError(f"件数: {count}"),
        )
    try:
        editor.require_editor()
    except editor.EditorNotSetError as error:
        fail("エディタが決まっていないので、add-situations を始められません", error)
    categories = _categories()
    try:
        generator = parts.make_generator()
        weaknesses = _weaknesses() if from_ng else []
    except SETUP_ERRORS as error:
        fail("add-situations の準備ができませんでした", error)

    persona = load_persona()
    batch_size = load_config().init.batch_size
    added = 0
    while added < count:
        size = min(batch_size, count - added)
        typer.echo(f"\n次の {size} 件を AI に作らせています…")
        try:
            items = generate_situations(
                generator, persona, categories, load_answers(), size, weaknesses
            )
        except InitGenerationError as error:
            fail(f"出題を AI に作らせられませんでした({added} 件は足してあります)", error)
        for item in items:
            pending = PendingSituation.model_validate(item.model_dump())
            label = f"{added + 1}/{count}"
            if present_situation(pending, categories, label, lambda: None) is None:
                typer.echo(f"中断しました。{added} 件を足しました(残りの出題は捨てます)")
                return
            added += 1
    typer.echo(f"\n{added} 件を足しました")


def _weaknesses() -> list[str]:
    """いちばん新しい回のローカル検査で NG にした発言。"""
    bucket = parts.make_bucket()
    latest = latest_check_summary(bucket)
    if latest is None or not latest.ng_bad_example_ids:
        fail(
            "ローカル検査で NG にした発言がありません(--from-ng なしで打ってください)",
            LookupError("checks/ に NG のある回がない"),
        )
    by_id = {example.id: example for example in load_bad_examples(bucket)}
    return [by_id[i].text for i in latest.ng_bad_example_ids if i in by_id]
