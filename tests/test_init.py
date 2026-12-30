"""init と categories(AI は偽物、エディタは差し替え、ファイルは tmp_path)。"""

import json
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from barubot.commands import editor, init, parts
from barubot.commands.cli import app
from barubot.generation.errors import GenerationCallError
from barubot.storage.data_files import (
    REQUIRED_ANSWERS,
    Answer,
    answers_ready,
    dumps_records,
    load_answers,
    load_categories,
    load_ng_topics,
)
from barubot.storage.init_progress import load_init_progress
from tests.fakes.claude import FakeTextGenerator

REPO = Path(__file__).resolve().parent.parent
WHEN = datetime(2026, 12, 30, 21, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
runner = CliRunner()


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copytree(REPO / "data", tmp_path / "data")
    shutil.copytree(REPO / "persona", tmp_path / "persona")
    shutil.copy(REPO / "config.toml", tmp_path / "config.toml")
    monkeypatch.setenv("BARUBOT_ROOT", str(tmp_path))
    monkeypatch.setenv("EDITOR", "fake-editor")
    monkeypatch.setattr(init, "now", lambda: WHEN)
    return tmp_path


@pytest.fixture
def generator(monkeypatch: pytest.MonkeyPatch) -> FakeTextGenerator:
    fake = FakeTextGenerator()
    monkeypatch.setattr(parts, "make_generator", lambda: fake)
    return fake


class FakeEditor:
    """エディタの差し替え。書く中身を順に返し、開いたときの参考(note)を控える。"""

    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.notes: list[str] = []

    def __call__(self, initial: str = "", note: str = "") -> str:
        self.notes.append(note)
        return self.texts.pop(0)


@pytest.fixture
def edit(monkeypatch: pytest.MonkeyPatch) -> Callable[[list[str]], FakeEditor]:
    def install(texts: list[str]) -> FakeEditor:
        fake = FakeEditor(texts)
        monkeypatch.setattr(editor, "edit_text", fake)
        return fake

    return install


def categories_json(*names: str) -> str:
    return json.dumps({"categories": list(names)}, ensure_ascii=False)


def items_json(*items: tuple[str, str], aim: str = "少ないので") -> str:
    rows = [{"situation": s, "category": c, "aim": aim} for s, c in items]
    return json.dumps({"items": rows}, ensure_ascii=False)


def batch(start: int, count: int = 10, category: str = "食べもの") -> str:
    return items_json(*[(f"場面{i}", category) for i in range(start, start + count)])


def seed_answers(root: Path, count: int, category: str = "食べもの") -> None:
    answers = [
        Answer(
            id=f"Q-{i:04d}",
            situation=f"昔の場面{i}",
            answer=f"答え{i}",
            is_ng=False,
            source="init",
            answered_at=WHEN,
            memo="",
            category=category,
        )
        for i in range(1, count + 1)
    ]
    (root / "data" / "answers.json").write_text(dumps_records(answers), encoding="utf-8")
    (root / "data" / "categories.json").write_text(
        json.dumps([{"name": category, "addedAt": WHEN.isoformat()}], ensure_ascii=False),
        encoding="utf-8",
    )


def test_first_batch_categories_answers_ng_and_interrupt(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    generator.responses = [categories_json("食べもの", "天気", "仕事"), batch(1)]
    # 分類の一覧を直す(仕事を消して趣味を足す)→ 1件目の回答 → 3件目の回答
    fake = edit(["食べもの\n天気\n\n趣味\n", "おいしかった\n\nまた行く", "雨だった"])
    # 1件目:回答、2件目:NG、3件目:回答、4件目:中断
    result = runner.invoke(app, ["init"], input="1\n2\n1\n3\n")

    assert result.exit_code == 0, result.output
    assert [c.name for c in load_categories(root)] == ["食べもの", "天気", "趣味"]
    answers = load_answers(root)
    assert [(a.id, a.situation, a.answer, a.is_ng) for a in answers] == [
        ("Q-0001", "場面1", "おいしかった\n\nまた行く", False),
        ("Q-0002", "場面2", "", True),
        ("Q-0003", "場面3", "雨だった", False),
    ]
    assert all(a.source == "init" and a.category == "食べもの" for a in answers)
    assert all(a.answered_at == WHEN and a.memo == "" for a in answers)
    (topic,) = load_ng_topics(root)
    assert (topic.id, topic.topic, topic.description, topic.source) == (
        "NG-0001",
        "場面2",
        "",
        "init",
    )
    assert topic.behavior.type == "none" and topic.behavior.text is None and topic.enabled

    progress = load_init_progress(root)
    assert progress.categories_confirmed
    assert [p.situation for p in progress.pending] == [f"場面{i}" for i in range(4, 11)]
    # 画面に出すもの
    assert "1件目/300" in result.stdout and "4件目/300" in result.stdout
    assert "出題の狙い:少ないので" in result.stdout
    assert "シチュエーション:場面1" in result.stdout
    assert "場面1" in fake.notes[1]  # 回答のエディタに出題を参考として出す
    assert "aim" not in (root / "data" / "answers.json").read_text()  # 狙いは残さない
    # AI に渡したもの:分類10〜15個、出題は10件
    assert "10〜15" in generator.calls[0].system
    assert "10 件" in generator.calls[1].user


def test_resume_continues_with_remaining_items(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    generator.responses = [categories_json("食べもの"), batch(1)]
    edit(["食べもの", "一"])
    runner.invoke(app, ["init"], input="1\n3\n")

    # 再開:AI を呼ばずに、2件目から出す
    edit(["二"])
    result = runner.invoke(app, ["init"], input="1\n3\n")
    assert result.exit_code == 0, result.output
    assert "2件目/300" in result.stdout and "シチュエーション:場面2" in result.stdout
    assert len(generator.calls) == 2
    assert [a.answer for a in load_answers(root)] == ["一", "二"]


def test_next_batch_gets_all_situations_and_recent_30_answers(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    seed_answers(root, 45)
    generator.responses = [batch(100)]
    edit([])
    runner.invoke(app, ["init"], input="3\n")

    user = generator.calls[0].user
    assert "昔の場面1\n" in user and "昔の場面45" in user  # 出題は全件
    assert "答え15\n" not in user and "答え16" in user and "答え45" in user  # 回答は直近30件
    assert "食べもの:45 件" in user


def test_unknown_category_add_to_list(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    seed_answers(root, 1)
    generator.responses = [items_json(*[("新しい場面", "音楽")] * 10)]
    edit(["好き"])
    result = runner.invoke(app, ["init"], input="y\n1\n3\n")

    assert result.exit_code == 0, result.output
    assert "一覧にない分類「音楽」" in result.stdout
    assert [c.name for c in load_categories(root)] == ["食べもの", "音楽"]
    assert load_answers(root)[-1].category == "音楽"


def test_unknown_category_choose_existing(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    seed_answers(root, 1)
    generator.responses = [items_json(*[("新しい場面", "音楽")] * 10)]
    edit(["好き"])
    # 1件目:足さない→既存から1番→回答、2件目:足さない→既存から1番→中断
    result = runner.invoke(app, ["init"], input="n\n1\n1\nn\n1\n3\n")

    assert result.exit_code == 0, result.output
    assert [c.name for c in load_categories(root)] == ["食べもの"]
    assert load_answers(root)[-1].category == "食べもの"


def test_editor_unset_stops_before_ai(
    root: Path, generator: FakeTextGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EDITOR")
    result = runner.invoke(app, ["init"])

    assert result.exit_code == 1
    assert result.stderr.splitlines()[0] == "エディタが決まっていないので、init を始められません"
    assert "EDITOR" in result.stderr
    assert generator.calls == []


def test_ai_fails_three_times_keeps_progress(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    seed_answers(root, 12)
    generator.responses = [
        GenerationCallError("落ちた"),
        "JSON ではない",
        batch(1, count=9),  # 件数が違う
        batch(1),  # 4回目は呼ばれない
    ]
    edit([])
    result = runner.invoke(app, ["init"])

    assert result.exit_code == 1
    lines = result.stderr.splitlines()
    assert lines[0] == "出題を AI に作らせられませんでした(答えた分は残っています)"
    assert lines[1].startswith("  InitGenerationError: 3 回続けて失敗した")
    assert len(generator.calls) == 3
    assert len(load_answers(root)) == 12
    assert load_init_progress(root).categories_confirmed


def test_broken_json_is_retried_then_succeeds(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    seed_answers(root, 1)
    generator.responses = ["{壊れた", "```json\n" + batch(1) + "\n```"]
    edit([])
    result = runner.invoke(app, ["init"], input="3\n")
    assert result.exit_code == 0, result.output
    assert len(generator.calls) == 2


def test_stops_at_300(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    seed_answers(root, 298)
    generator.responses = [batch(1, count=2)]  # 残り2件だけ頼む
    edit(["a", "b"])
    result = runner.invoke(app, ["init"], input="1\n1\n")

    assert result.exit_code == 0, result.output
    assert "2 件" in generator.calls[0].user
    assert "300件目/300" in result.stdout
    assert "300 件そろいました" in result.stdout
    assert not (root / "private" / "init_progress.json").exists()
    assert answers_ready(root)

    # 300件を超えたあとに打っても、何もしない
    again = runner.invoke(app, ["init"])
    assert again.exit_code == 0
    assert "そろっています" in again.stdout
    assert len(generator.calls) == 1


def test_empty_answer_shows_menu_again(
    root: Path, generator: FakeTextGenerator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    seed_answers(root, 1)
    generator.responses = [batch(1)]
    edit(["", "書いた"])
    result = runner.invoke(app, ["init"], input="1\n1\n3\n")
    assert result.exit_code == 0, result.output
    assert "回答が空でした" in result.stdout
    assert load_answers(root)[-1].answer == "書いた"


def test_categories_output(root: Path) -> None:
    seed_answers(root, 3)
    (root / "data" / "categories.json").write_text(
        json.dumps(
            [{"name": n, "addedAt": WHEN.isoformat()} for n in ["天気", "食べもの"]],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    answers = load_answers(root)
    answers[0] = answers[0].model_copy(update={"is_ng": True, "answer": ""})
    (root / "data" / "answers.json").write_text(dumps_records(answers), encoding="utf-8")

    result = runner.invoke(app, ["categories"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == ["食べもの\t3", "天気\t0", "合計\t3(うち NG 1)"]


def test_required_answers_is_300() -> None:
    assert REQUIRED_ANSWERS == 300
