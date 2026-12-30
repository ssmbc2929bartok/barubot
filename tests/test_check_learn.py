"""check・learn・add-situations。

AI は偽物、エディタは差し替え、Firestore はエミュレータ、バケットは偽物。
"""

import json
import os
import random
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from google.cloud import firestore
from typer.testing import CliRunner

from barubot.commands import check, editor, learn, parts
from barubot.commands.cli import app
from barubot.generation.prompt_files import load_prompt
from barubot.pipelines.generation_data import Summary, load_generation_data
from barubot.pipelines.generation_flows import GenerationDeps
from barubot.retrieval.vector_search import FirestoreVectorSearch
from barubot.storage.bad_examples import BadExample, load_bad_examples, save_bad_examples
from barubot.storage.check_results import CheckSummary, latest_check_summary, write_check_summary
from barubot.storage.config import load_config
from barubot.storage.data_files import dumps_records, load_answers
from barubot.storage.firestore_store import FirestoreStore
from tests.fakes.bucket import FakeBucket
from tests.fakes.voyage import FakeEmbedder
from tests.generation_helpers import (
    NOW,
    Call,
    RoutingGenerator,
    answer,
    failed,
    passed,
    reply,
    text,
)
from tests.test_init import FakeEditor, batch

pytestmark = pytest.mark.emulator
REPO = Path(__file__).resolve().parent.parent
runner = CliRunner()


class Generator(RoutingGenerator):
    """検査は、本文に「ダメ」があれば不合格、なければ合格。"""

    def generate(self, system: str, user: str, max_tokens: int) -> str:
        if self._systems.get(system) == "check":
            self.calls.append(Call("check", user))
            body = user.split("# 検査する文\n", 1)[1].split("\n", 1)[0]
            return failed("ダメと書いた", "badExample") if "ダメ" in body else passed()
        return super().generate(system, user, max_tokens)


class FakeLocal:
    def __init__(
        self, store: FirestoreStore, client: firestore.Client, generator: Generator
    ) -> None:
        self.bucket = FakeBucket()
        self.store = store
        self.generator = generator
        self.embedder = FakeEmbedder()
        self.search = FirestoreVectorSearch(client)

    def summary(self) -> Summary | None:
        return None

    def deps(self, rng: random.Random) -> GenerationDeps:
        return GenerationDeps(
            generator=self.generator,
            embedder=self.embedder,
            search=self.search,
            store=self.store,
            data=load_generation_data(self.bucket),
            config=load_config(),
            rng=rng,
            now=lambda: NOW,
        )


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copytree(REPO / "data", tmp_path / "data")
    shutil.copytree(REPO / "persona", tmp_path / "persona")
    config = (REPO / "config.toml").read_text(encoding="utf-8")
    (tmp_path / "config.toml").write_text(
        config.replace("batch_size = 100", "batch_size = 4"), encoding="utf-8"
    )
    for name, prefix, body in [
        ("aizuchi", "A", "なるほど"),
        ("ng_common", "C", "やめとく"),
        ("apology", "S", "ごめん"),
    ]:
        item = {
            "id": f"{prefix}-0001",
            "text": body,
            "addedAt": NOW.isoformat(),
            "memo": "",
            "enabled": True,
        }
        (tmp_path / "data" / f"{name}.json").write_text(json.dumps([item]), encoding="utf-8")
    (tmp_path / "data" / "answers.json").write_text(dumps_records([answer(1)]), encoding="utf-8")
    (tmp_path / "data" / "categories.json").write_text(
        json.dumps([{"name": "日常", "addedAt": NOW.isoformat()}]), encoding="utf-8"
    )
    monkeypatch.setenv("BARUBOT_ROOT", str(tmp_path))
    monkeypatch.setenv("EDITOR", "fake-editor")
    for module in (check, learn):
        monkeypatch.setattr(module, "now", lambda: NOW)
    monkeypatch.setattr(check, "POST_BATCH", 1)  # 並列の順番に左右されないよう1件ずつ
    return tmp_path


@pytest.fixture
def generator() -> Generator:
    return Generator()


@pytest.fixture
def local(
    root: Path,
    firestore_client: firestore.Client,
    generator: Generator,
    monkeypatch: pytest.MonkeyPatch,
) -> FakeLocal:
    fake = FakeLocal(FirestoreStore(firestore_client, 90), firestore_client, generator)
    monkeypatch.setattr(check, "make_local_parts", lambda: fake)
    monkeypatch.setattr(parts, "make_generator", lambda: generator)
    monkeypatch.setattr(parts, "make_bucket", lambda: fake.bucket)
    return fake


@pytest.fixture
def edit(monkeypatch: pytest.MonkeyPatch) -> Callable[[list[str]], FakeEditor]:
    def install(texts: list[str]) -> FakeEditor:
        fake = FakeEditor(texts)
        monkeypatch.setattr(editor, "edit_text", fake)
        return fake

    return install


def _small(monkeypatch: pytest.MonkeyPatch, posts: int, replies: int) -> None:
    monkeypatch.setattr(check, "POST_COUNT", posts)
    monkeypatch.setattr(check, "REPLY_COUNT", replies)


# --- check ---


@pytest.mark.parametrize(("ng", "passed_"), [(4, True), (5, False)])
def test_check_boundary_and_records(
    local: FakeLocal,
    generator: Generator,
    edit: Callable[[list[str]], FakeEditor],
    monkeypatch: pytest.MonkeyPatch,
    ng: int,
    passed_: bool,
) -> None:
    _small(monkeypatch, posts=6, replies=1)
    generator.add("post", *[text(f"投稿{i}") for i in range(6)])
    generator.add("reply", reply("返したよ"))
    # ポスト:先頭の1件だけ理由つき NG、続いて NG、残りは OK。リプ:NG(理由つき)
    verdicts = ["3"] + ["2"] * (ng - 1) + ["1"] * (6 - ng)
    edit(["理由1", "ほかの人の返信", "リプの理由"])
    result = runner.invoke(app, ["check"], input="\n".join([*verdicts, "1", "3"]) + "\n")

    assert result.exit_code == 0, result.output
    assert ("合格" if passed_ else "不合格") in result.stdout.splitlines()[-1]
    summary = latest_check_summary(local.bucket)
    assert summary is not None
    assert (summary.post_count, summary.post_ng, summary.reply_count, summary.reply_ng) == (
        6,
        ng,
        1,
        1,
    )
    assert summary.passed is passed_ and summary.skipped == 0
    examples = load_bad_examples(local.bucket)
    assert [e.id for e in examples] == [f"B-C-{i:04d}" for i in range(1, ng + 2)]
    assert summary.ng_bad_example_ids == [e.id for e in examples]
    assert (examples[0].reason, examples[0].context, examples[0].source) == ("理由1", None, "check")
    assert (examples[-1].text, examples[-1].context, examples[-1].reason) == (
        "返したよ",
        "ほかの人の返信",
        "リプの理由",
    )
    assert local.bucket.list("checks/") == ["checks/0001.json"]
    assert "投稿" not in local.bucket.read_text("checks/0001.json")  # 本文は残さない


def test_check_skipped_posts_are_not_counted(
    local: FakeLocal,
    generator: Generator,
    edit: Callable[[list[str]], FakeEditor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _small(monkeypatch, posts=2, replies=0)
    generator.add("post", *[text("ダメ投稿")] * 6, text("いい1"), text("いい2"))
    edit([])
    result = runner.invoke(app, ["check"], input="1\n1\n")

    assert result.exit_code == 0, result.output
    summary = latest_check_summary(local.bucket)
    assert summary is not None
    assert (summary.post_count, summary.skipped) == (2, 1)


def test_check_interrupt_and_resume(
    local: FakeLocal,
    generator: Generator,
    edit: Callable[[list[str]], FakeEditor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _small(monkeypatch, posts=3, replies=0)
    generator.add("post", text("一"), text("二"))
    edit([])
    first = runner.invoke(app, ["check"], input="1\n4\n")
    assert first.exit_code == 0, first.output
    assert "中断しました" in first.stdout
    progress = json.loads((local_root() / "private" / "check_progress.json").read_text())
    assert [p["verdict"] for p in progress["posts"]] == ["ok", None]

    generator.add("post", text("三"))
    second = runner.invoke(app, ["check"], input="2\n1\n")
    assert second.exit_code == 0, second.output
    assert "ポスト 2/3" in second.stdout and "二" in second.stdout
    assert len(generator.of("post")) == 3  # 見せた分は作り直さない
    summary = latest_check_summary(local.bucket)
    assert summary is not None and summary.post_ng == 1
    assert not (local_root() / "private" / "check_progress.json").exists()


def local_root() -> Path:
    return Path(os.environ["BARUBOT_ROOT"])


@pytest.mark.parametrize(("choice", "posts_generated"), [("1", 2), ("2", 3)])
def test_check_data_changed_choice(
    local: FakeLocal,
    generator: Generator,
    edit: Callable[[list[str]], FakeEditor],
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
    posts_generated: int,
) -> None:
    _small(monkeypatch, posts=2, replies=0)
    generator.add("post", text("一"), text("二"), text("三"))
    edit([])
    runner.invoke(app, ["check"], input="4\n")
    (local_root() / "persona" / "persona.md").write_text("書き換えた設定文", encoding="utf-8")

    result = runner.invoke(app, ["check"], input=f"{choice}\n1\n1\n")
    assert result.exit_code == 0, result.output
    assert "書き換わっています" in result.stdout
    assert len(generator.of("post")) == posts_generated


def test_check_syncs_answer_embeddings_first(
    local: FakeLocal,
    generator: Generator,
    edit: Callable[[list[str]], FakeEditor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _small(monkeypatch, posts=0, replies=0)
    edit([])
    runner.invoke(app, ["check"])
    assert [i for i, _ in local.store.list_answer_embeddings()] == ["Q-0001"]


def test_check_editor_unset(
    local: FakeLocal, generator: Generator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EDITOR")
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 1
    assert "エディタが決まっていないので、check を始められません" in result.stderr
    assert generator.calls == []


# --- learn ---


def test_learn_four_outcomes(
    local: FakeLocal, generator: Generator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    generator.add("reply", *[reply(f"回答{i}") for i in range(1, 5)])
    generator_items = json.dumps(
        {"items": [{"situation": f"出題{i}", "category": "日常", "aim": "a"} for i in range(1, 5)]},
        ensure_ascii=False,
    )
    monkeypatch_init(local, generator_items)
    edit(["書き直した回答2", "NG の理由"])
    # 1件目 OK、2件目 書き直す、3件目 NG、4件目 NG(理由)
    result = runner.invoke(app, ["learn"], input="1\n2\n3\n4\n")

    assert result.exit_code == 0, result.output
    learned = [a for a in load_answers() if a.source == "learn"]
    assert [(a.id, a.situation, a.answer, a.category) for a in learned] == [
        ("Q-X-0001", "出題1", "回答1", "日常"),
        ("Q-X-0002", "出題2", "書き直した回答2", "日常"),
    ]
    examples = load_bad_examples(local.bucket)
    assert [(e.id, e.text, e.context, e.reason, e.source) for e in examples] == [
        ("B-L-0001", "回答3", "出題3", "", "learn"),
        ("B-L-0002", "回答4", "出題4", "NG の理由", "learn"),
    ]
    # シチュエーションを「相手の発言」として返信の流れに渡す
    assert "相手の発言:出題1" in generator.of("reply")[0].user
    assert "自己学習の 4 件が終わりました" in result.stdout


def monkeypatch_init(local: FakeLocal, *responses: str) -> None:
    """出題づくり(init と同じ指示文)の応答を仕込む。"""
    systems = local.generator._systems
    systems[load_prompt("init_situations")] = "init"
    local.generator.add("init", *responses)


def test_learn_interrupt_and_resume_keeps_reply(
    local: FakeLocal, generator: Generator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    monkeypatch_init(local, batch(1, count=4, category="日常"))
    generator.add("reply", reply("回答1"), reply("回答2"))
    edit([])
    runner.invoke(app, ["learn"], input="1\n5\n")
    replies_before = len(generator.of("reply"))

    generator.add("reply", reply("回答3"), reply("回答4"))
    result = runner.invoke(app, ["learn"], input="1\n1\n1\n")
    assert result.exit_code == 0, result.output
    assert "2/4" in result.stdout and "ばるぼっと:回答2" in result.stdout
    assert replies_before == 2 and len(generator.of("reply")) == 4  # 2件目は作り直さない
    assert [a.id for a in load_answers() if a.source == "learn"] == [
        f"Q-X-{i:04d}" for i in range(1, 5)
    ]


# --- add-situations ---


def test_add_situations_requires_count(local: FakeLocal) -> None:
    result = runner.invoke(app, ["add-situations"])
    assert result.exit_code == 1
    assert "件数を書いてください" in result.stderr


def test_add_situations_from_ng_passes_latest_check_ng(
    local: FakeLocal, generator: Generator, edit: Callable[[list[str]], FakeEditor]
) -> None:
    def bad(n: int, body: str) -> BadExample:
        return BadExample(
            id=f"B-C-{n:04d}", text=body, context=None, reason="", source="check", added_at=NOW
        )

    save_bad_examples(local.bucket, [bad(1, "古い回の NG"), bad(2, "最新の回の NG")])
    for ids in (["B-C-0001"], ["B-C-0002"]):
        write_check_summary(
            local.bucket,
            CheckSummary(
                checked_at=NOW, post_count=200, post_ng=1, reply_count=200, reply_ng=0, skipped=0,
                ng_bad_example_ids=ids, passed=True,
            ),
        )  # fmt: skip
    monkeypatch_init(local, batch(1, count=2, category="日常"))
    edit(["答えA"])
    result = runner.invoke(app, ["add-situations", "2", "--from-ng"], input="1\n2\n")

    assert result.exit_code == 0, result.output
    user = generator.of("init")[0].user
    assert "最新の回の NG" in user and "古い回の NG" not in user
    assert "2 件" in user
    added = load_answers()[1:]
    assert [(a.id, a.source, a.is_ng) for a in added] == [
        ("Q-0002", "init", False),
        ("Q-0003", "init", True),
    ]
