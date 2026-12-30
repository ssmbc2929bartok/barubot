"""シチュエーション回答集づくり:init と categories(FR-05)。"""

from collections.abc import Callable
from datetime import datetime
from typing import NoReturn
from zoneinfo import ZoneInfo

import typer

from barubot.commands import editor, parts
from barubot.pipelines.init_flow import (
    InitGenerationError,
    category_counts,
    generate_categories,
    generate_situations,
)
from barubot.storage.config import load_config
from barubot.storage.data_files import (
    REQUIRED_ANSWERS,
    Answer,
    Behavior,
    Category,
    NgTopic,
    append_answer,
    append_categories,
    append_ng_topic,
    count_init_answers,
    load_answers,
    load_categories,
    load_ng_topics,
    next_id,
)
from barubot.storage.init_progress import (
    InitProgress,
    PendingSituation,
    clear_init_progress,
    load_init_progress,
    save_init_progress,
)
from barubot.storage.persona import load_persona

JST = ZoneInfo("Asia/Tokyo")


def now() -> datetime:
    """いまの日時(テストで差し替える)。"""
    return datetime.now(JST)


def fail(message: str, error: BaseException) -> NoReturn:
    """日本語の1行(何が起きたか)と、元のエラーを出して終わる。"""
    typer.echo(message, err=True)
    typer.echo(f"  {type(error).__name__}: {error}", err=True)
    raise typer.Exit(1)


def choose(title: str, options: list[str]) -> int:
    """番号つきで並べ、選ばれた番号(0から)を返す。"""
    typer.echo(title)
    for number, option in enumerate(options, start=1):
        typer.echo(f"  {number}. {option}")
    while True:
        picked: int = typer.prompt("番号", type=int)
        if 1 <= picked <= len(options):
            return picked - 1
        typer.echo(f"1〜{len(options)} の番号を入れてください")


def _confirm_categories(draft: list[str]) -> list[str]:
    typer.echo("分類の一覧の案ができました。エディタで直して(1行に1分類)、保存して閉じてください")
    while True:
        text = editor.edit_text(
            "\n".join(draft), "分類の一覧の案。行を足す・消す・書き換えるのは自由"
        )
        names = list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))
        if names:
            return names
        typer.echo("分類が1つもありません。もう一度書いてください")


def _ensure_categories(progress: InitProgress, generate: Callable[[], list[str]]) -> list[str]:
    existing = [category.name for category in load_categories()]
    if existing:
        if not progress.categories_confirmed:
            progress.categories_confirmed = True
            save_init_progress(progress)
        return existing
    try:
        draft = generate()
    except InitGenerationError as error:
        fail(
            "分類の一覧を AI に作らせられませんでした(もう一度 barubot init を打ってください)",
            error,
        )
    names = _confirm_categories(draft)
    added = now()
    append_categories([Category(name=name, added_at=added) for name in names])
    progress.categories_confirmed = True
    save_init_progress(progress)
    typer.echo(f"分類の一覧を {len(names)} 個で確定しました(data/categories.json)")
    return names


def settle_category(item: PendingSituation, categories: list[str]) -> str:
    """一覧にない分類なら、足すか、既存から選ぶかを本人に聞く。"""
    if item.category in categories:
        return item.category
    typer.echo(f"AI が一覧にない分類「{item.category}」をつけました")
    if typer.confirm(f"「{item.category}」を分類の一覧に足しますか", default=False):
        append_categories([Category(name=item.category, added_at=now())])
        categories.append(item.category)
        return item.category
    return categories[choose("既存の一覧から分類を選んでください", categories)]


def write_answer(item: PendingSituation, category: str, text: str | None) -> str:
    answers = load_answers()
    answer_id = next_id("Q-", (answer.id for answer in answers))
    answered = now()
    if text is None:
        topics = load_ng_topics()
        append_ng_topic(
            NgTopic(
                id=next_id("NG-", (topic.id for topic in topics)),
                topic=item.situation,
                description="",
                behavior=Behavior(type="none", text=None),
                source="init",
                added_at=answered,
                memo="",
                enabled=True,
            )
        )
    append_answer(
        Answer(
            id=answer_id,
            situation=item.situation,
            answer=text or "",
            is_ng=text is None,
            source="init",
            answered_at=answered,
            memo="",
            category=category,
        )
    )
    return answer_id


def ask_answer(item: PendingSituation) -> str:
    """エディタで回答を書かせる。空文字なら、呼び出し側がもう一度メニューを出す。"""
    note = f"シチュエーション:{item.situation}\n(本人の口調で、X に書くつもりで答える)"
    return editor.edit_text("", note)


def present_situation(
    item: PendingSituation, categories: list[str], label: str, on_change: Callable[[], None]
) -> str | None:
    """出題を1件見せて、回答する/NG/中断を選ばせる。書いた回答集の ID、中断なら None。

    一覧にない分類を選び直したら `item.category` を書き換えて `on_change` を呼ぶ。
    init と add-situations で使う。
    """
    typer.echo(f"\n―― {label} ――")
    category = settle_category(item, categories)
    if category != item.category:
        item.category = category  # 選び直した分類を途中経過にも残す
        on_change()
    typer.echo(f"分類:{category}")
    typer.echo(f"出題の狙い:{item.aim}")
    typer.echo(f"シチュエーション:{item.situation}")
    while True:
        choice = choose("どうしますか", ["回答する", "NG(答えたくない話題)", "中断"])
        if choice == 2:
            return None
        text: str | None = None
        if choice == 0:
            text = ask_answer(item)
            if not text:
                typer.echo("回答が空でした。もう一度選んでください")
                continue
        answer_id = write_answer(item, category, text)
        suffix = "(NG。NG話題リストにも入れました)" if text is None else ""
        typer.echo(f"{answer_id} を書きました{suffix}")
        return answer_id


def init() -> None:
    """シチュエーションを10件ずつ出し、対話で回答して回答集を作る。続きから再開できる。"""
    answered = count_init_answers(load_answers())
    if answered >= REQUIRED_ANSWERS:
        typer.echo(
            f"init の回答はもう {answered} 件あり、{REQUIRED_ANSWERS} 件そろっています。"
            "足すときは barubot add-situations を使ってください"
        )
        return
    try:
        editor.require_editor()
    except editor.EditorNotSetError as error:
        fail("エディタが決まっていないので、init を始められません", error)

    batch_size = load_config().init.batch_size
    persona = load_persona()
    try:
        generator = parts.make_generator()
    except parts.MissingSettingError as error:
        fail("init の準備ができませんでした", error)

    progress = load_init_progress()
    categories = _ensure_categories(progress, lambda: generate_categories(generator, persona))

    while answered < REQUIRED_ANSWERS:
        if not progress.pending:
            answers = [a for a in load_answers() if a.source == "init"]
            count = min(batch_size, REQUIRED_ANSWERS - answered)
            typer.echo(f"\n次の {count} 件を AI に作らせています…")
            try:
                items = generate_situations(generator, persona, categories, answers, count)
            except InitGenerationError as error:
                fail("出題を AI に作らせられませんでした(答えた分は残っています)", error)
            progress.pending = [PendingSituation.model_validate(i.model_dump()) for i in items]
            save_init_progress(progress)

        item = progress.pending[0]
        label = f"{answered + 1}件目/{REQUIRED_ANSWERS}"
        answer_id = present_situation(item, categories, label, lambda: save_init_progress(progress))
        if answer_id is None:
            save_init_progress(progress)
            typer.echo(f"中断しました。いまは {answered} 件です。barubot init で続きから再開します")
            return
        progress.pending.pop(0)
        save_init_progress(progress)
        answered += 1

    clear_init_progress()
    typer.echo(f"\n{REQUIRED_ANSWERS} 件そろいました")


def categories() -> None:
    """回答集の分類ごとの件数を見る。"""
    answers = load_answers()
    names = [category.name for category in load_categories()]
    counts = category_counts(names, answers)
    for name, count in sorted(counts.items(), key=lambda pair: -pair[1]):
        typer.echo(f"{name}\t{count}")
    ng = sum(1 for answer in answers if answer.is_ng)
    typer.echo(f"合計\t{len(answers)}(うち NG {ng})")
