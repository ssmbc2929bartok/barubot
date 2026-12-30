import json
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from google.api_core.exceptions import ServiceUnavailable
from google.cloud import firestore
from typer.testing import CliRunner

from barubot.commands import summary
from barubot.commands.cli import app
from barubot.generation.errors import GenerationCallError
from barubot.storage.firestore_models import RuntimeSettings
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.summary_store import list_versions, read_version
from tests.fakes.bucket import FakeBucket
from tests.fakes.claude import FakeTextGenerator

runner = CliRunner()
JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 30, 22, 0, tzinfo=JST)


class FakeStore:
    """要約のコマンドが使う所だけの FirestoreStore の偽物。"""

    def __init__(self) -> None:
        self.runtime = RuntimeSettings()
        self.texts = ["過去の投稿"]
        self.error: Exception | None = None

    def get_runtime(self) -> RuntimeSettings:
        if self.error:
            raise self.error
        return self.runtime

    def update_runtime(self, **fields: object) -> None:
        if self.error:
            raise self.error
        self.runtime = self.runtime.model_copy(update=fields)

    def iter_past_post_texts_newest_first(self) -> Iterator[str]:
        yield from self.texts


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> FakeBucket:
    bucket = FakeBucket()
    monkeypatch.setattr(summary, "make_bucket", lambda: bucket)
    return bucket


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    store = FakeStore()
    monkeypatch.setattr(summary, "make_store", lambda: store)
    return store


@pytest.fixture
def generator(monkeypatch: pytest.MonkeyPatch) -> FakeTextGenerator:
    generator = FakeTextGenerator()
    monkeypatch.setattr(summary, "make_generator", lambda: generator)
    return generator


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "now", lambda: NOW)


def _ok(text: str) -> str:
    return json.dumps({"text": text}, ensure_ascii=False)


# --- show ---


def test_show_prints_text_to_stdout_and_date_to_stderr(bucket: FakeBucket) -> None:
    bucket.write_text("summary/2026-11-01.md", "## 古い\n")
    bucket.write_text("summary/2026-12-01.md", "## 新しい\n")

    result = runner.invoke(app, ["summary", "show"])

    assert result.exit_code == 0, result.output
    assert result.stdout == "## 新しい\n"
    assert result.stderr == "作成日: 2026-12-01\n"


def test_show_past_version(bucket: FakeBucket) -> None:
    bucket.write_text("summary/2026-11-01.md", "古い")
    bucket.write_text("summary/2026-12-01.md", "新しい")

    result = runner.invoke(app, ["summary", "show", "1"])

    assert result.exit_code == 0, result.output
    assert result.stdout == "古い\n"
    assert "作成日: 2026-11-01" in result.stderr


def test_show_without_summary(bucket: FakeBucket) -> None:
    result = runner.invoke(app, ["summary", "show"])

    assert result.exit_code == 1
    assert "要約がまだありません" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("n", ["3", "-1", "a"])
def test_show_rejects_out_of_range(bucket: FakeBucket, n: str) -> None:
    bucket.write_text("summary/2026-12-01.md", "新しい")

    result = runner.invoke(app, ["summary", "show", "--", n])

    assert result.exit_code != 0
    assert result.stdout == ""


# --- approve ---


def test_approve_without_summary(bucket: FakeBucket, store: FakeStore) -> None:
    result = runner.invoke(app, ["summary", "approve"])

    assert result.exit_code == 1
    assert "要約がまだありません" in result.stderr
    assert store.runtime.summary_approved_at is None


def test_approve_twice_is_error(bucket: FakeBucket, store: FakeStore) -> None:
    bucket.write_text("summary/2026-12-01.md", "要約")
    store.runtime = RuntimeSettings(summary_approved_at=NOW - timedelta(days=1))

    result = runner.invoke(app, ["summary", "approve"])

    assert result.exit_code == 1
    assert "すでにOK済みです" in result.stderr
    assert store.runtime.summary_approved_at == NOW - timedelta(days=1)


def test_approve_sets_time(bucket: FakeBucket, store: FakeStore) -> None:
    bucket.write_text("summary/2026-12-01.md", "要約")

    result = runner.invoke(app, ["summary", "approve"])

    assert result.exit_code == 0, result.output
    assert "OKにしました" in result.stdout
    assert store.runtime.summary_approved_at == NOW


def test_approve_firestore_error(bucket: FakeBucket, store: FakeStore) -> None:
    bucket.write_text("summary/2026-12-01.md", "要約")
    store.error = ServiceUnavailable("落ちている")  # type: ignore[no-untyped-call]

    result = runner.invoke(app, ["summary", "approve"])

    assert result.exit_code == 1
    assert "OKにできませんでした" in result.stderr
    assert "ServiceUnavailable" in result.stderr


# --- redo ---


def test_redo_creates_first_summary(
    bucket: FakeBucket, store: FakeStore, generator: FakeTextGenerator
) -> None:
    generator.responses = [_ok("## 初回")]

    result = runner.invoke(app, ["summary", "redo"])

    assert result.exit_code == 0, result.output
    assert "作り直しました。`barubot summary show` で確かめてください" in result.stdout
    assert "## 初回" not in result.output
    assert read_version(bucket, 0) == (date(2026, 12, 30), "## 初回")


def test_redo_replaces_latest_with_order(
    bucket: FakeBucket, store: FakeStore, generator: FakeTextGenerator
) -> None:
    bucket.write_text("summary/2026-11-01.md", "古い")
    bucket.write_text("summary/2026-12-01.md", "最新")
    generator.responses = [_ok("直した")]

    result = runner.invoke(app, ["summary", "redo", "音楽の話を厚めに"])

    assert result.exit_code == 0, result.output
    assert generator.calls[0].system.endswith("音楽の話を厚めに")
    assert [p for _, p in list_versions(bucket)] == [
        "summary/2026-12-30.md",
        "summary/2026-11-01.md",
    ]


def test_redo_retries_three_times_then_succeeds(
    bucket: FakeBucket, store: FakeStore, generator: FakeTextGenerator
) -> None:
    generator.responses = [
        GenerationCallError("1"),
        "壊れた{",
        GenerationCallError("3"),
        _ok("4回目"),
    ]

    result = runner.invoke(app, ["summary", "redo"])

    assert result.exit_code == 0, result.output
    assert len(generator.calls) == 4
    assert read_version(bucket, 0)[1] == "4回目"


def test_redo_gives_up_after_three_retries(
    bucket: FakeBucket, store: FakeStore, generator: FakeTextGenerator
) -> None:
    bucket.write_text("summary/2026-12-01.md", "最新")
    generator.responses = [GenerationCallError(str(i)) for i in range(5)]

    result = runner.invoke(app, ["summary", "redo"])

    assert result.exit_code == 1
    assert len(generator.calls) == 4
    lines = result.stderr.splitlines()
    assert lines[0] == "要約の作り直しに失敗しました"
    assert "GenerationCallError: 3" in lines[1]
    assert read_version(bucket, 0) == (date(2026, 12, 1), "最新")


def test_redo_without_past_posts(
    bucket: FakeBucket, store: FakeStore, generator: FakeTextGenerator
) -> None:
    store.texts = []

    result = runner.invoke(app, ["summary", "redo"])

    assert result.exit_code == 1
    assert "要約の作り直しに失敗しました" in result.stderr
    assert generator.calls == []


# --- upload ---


def test_upload_replaces_latest(bucket: FakeBucket, tmp_path: Path) -> None:
    bucket.write_text("summary/2026-12-01.md", "最新")
    path = tmp_path / "summary.md"
    path.write_text("## 書き直した\n", encoding="utf-8")

    result = runner.invoke(app, ["summary", "upload", str(path)])

    assert result.exit_code == 0, result.output
    assert "上げました" in result.stdout
    assert list_versions(bucket) == [(date(2026, 12, 30), "summary/2026-12-30.md")]
    assert bucket.read_text("summary/2026-12-30.md") == "## 書き直した\n"


@pytest.mark.parametrize("content", ["", "  \n\n"])
def test_upload_empty_file_is_error(bucket: FakeBucket, tmp_path: Path, content: str) -> None:
    bucket.write_text("summary/2026-12-01.md", "最新")
    path = tmp_path / "summary.md"
    path.write_text(content, encoding="utf-8")

    result = runner.invoke(app, ["summary", "upload", str(path)])

    assert result.exit_code == 1
    assert "要約のファイルが空です" in result.stderr
    assert bucket.read_text("summary/2026-12-01.md") == "最新"


def test_upload_missing_file(bucket: FakeBucket, tmp_path: Path) -> None:
    result = runner.invoke(app, ["summary", "upload", str(tmp_path / "ない.md")])

    assert result.exit_code == 1
    assert "要約のファイルを読めませんでした" in result.stderr
    assert "FileNotFoundError" in result.stderr


# --- summary-rate ---


@pytest.mark.parametrize(("value", "expected"), [("0", 0.0), ("0.2", 0.2), ("1", 1.0)])
def test_summary_rate_writes_runtime(store: FakeStore, value: str, expected: float) -> None:
    result = runner.invoke(app, ["summary-rate", value])

    assert result.exit_code == 0, result.output
    assert f"要約を添える確率を {expected} にしました" in result.stdout
    assert store.runtime.summary_rate == expected


@pytest.mark.parametrize("value", ["20", "1.01", "-0.1", "abc", "nan"])
def test_summary_rate_rejects_out_of_range(store: FakeStore, value: str) -> None:
    result = runner.invoke(app, ["summary-rate", "--", value])

    assert result.exit_code != 0
    assert store.runtime.summary_rate is None


def test_summary_rate_firestore_error(store: FakeStore) -> None:
    store.error = ServiceUnavailable("落ちている")  # type: ignore[no-untyped-call]

    result = runner.invoke(app, ["summary-rate", "0.2"])

    assert result.exit_code == 1
    assert "要約を添える確率を変えられませんでした" in result.stderr


# --- Firestore エミュレータでの通し ---


@pytest.mark.emulator
def test_approve_and_rate_with_emulator(
    firestore_client: firestore.Client, bucket: FakeBucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FirestoreStore(firestore_client, reply_log_retention_days=90)
    monkeypatch.setattr(summary, "make_store", lambda: store)
    bucket.write_text("summary/2026-12-01.md", "要約")

    assert runner.invoke(app, ["summary-rate", "0.25"]).exit_code == 0
    assert runner.invoke(app, ["summary", "approve"]).exit_code == 0
    assert runner.invoke(app, ["summary", "approve"]).exit_code == 1

    runtime = store.get_runtime()
    assert runtime.summary_rate == 0.25
    assert runtime.summary_approved_at == NOW
