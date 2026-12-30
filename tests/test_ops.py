"""stop・resume・unblock・status。Cloud Tasks と Admin API は偽物、Firestore はエミュレータ。"""

from datetime import timedelta

import pytest
from google.cloud import firestore
from typer.testing import CliRunner

from barubot.commands import ops, parts
from barubot.commands.cli import app
from barubot.storage.firestore_models import AutoAddedRule, BlockedUser, PendingMention
from barubot.storage.firestore_store import FirestoreStore
from tests.fakes.admin_cost import FakeCostReporter
from tests.fakes.tasks import FakeTaskQueue
from tests.generation_helpers import NOW

pytestmark = pytest.mark.emulator
runner = CliRunner()


@pytest.fixture
def store(firestore_client: firestore.Client, monkeypatch: pytest.MonkeyPatch) -> FirestoreStore:
    fake = FirestoreStore(firestore_client, 90)
    monkeypatch.setattr(parts, "make_firestore_store", lambda: fake)
    monkeypatch.setattr(ops, "now", lambda: NOW)
    return fake


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> FakeTaskQueue:
    fake = FakeTaskQueue()
    monkeypatch.setattr(parts, "make_task_queue", lambda: fake)
    return fake


@pytest.fixture
def cost(monkeypatch: pytest.MonkeyPatch) -> FakeCostReporter:
    fake = FakeCostReporter()
    monkeypatch.setattr(parts, "make_cost_reporter", lambda: fake)
    return fake


def mention(n: int) -> PendingMention:
    return PendingMention(
        text=f"停止中に来た{n}",
        author_id="200",
        author_username="someone",
        author_display_name="だれか",
        conversation_id="c1",
        in_reply_to_post_id=None,
        received_at=NOW,
    )


def block(store: FirestoreStore, user_id: str, username: str, days_ago: int = 0) -> None:
    store.set_blocked_user(
        user_id,
        BlockedUser(
            username=username, trigger_post_id="t", created_at=NOW - timedelta(days=days_ago)
        ),
    )


# --- stop / resume ---


def test_stop_asks_first(store: FirestoreStore) -> None:
    result = runner.invoke(app, ["stop"], input="n\n")
    assert "止めませんでした" in result.stdout and store.get_runtime().stopped is None
    result = runner.invoke(app, ["stop"], input="y\n")
    assert result.exit_code == 0 and store.get_runtime().stopped is True


def test_stop_yes_skips_confirmation(store: FirestoreStore) -> None:
    result = runner.invoke(app, ["stop", "--yes"])
    assert result.exit_code == 0 and "?" not in result.stdout
    assert store.get_runtime().stopped is True


def test_stop_has_no_short_option(store: FirestoreStore) -> None:
    assert runner.invoke(app, ["stop", "-y"]).exit_code == 2


def test_resume_asks_and_enqueues_pending(store: FirestoreStore, queue: FakeTaskQueue) -> None:
    store.update_runtime(stopped=True)
    store.set_pending_mention("p1", mention(1))
    store.set_pending_mention("p2", mention(2))

    assert "再開しませんでした" in runner.invoke(app, ["resume"], input="n\n").stdout
    assert store.get_runtime().stopped is True and queue.enqueued == []

    result = runner.invoke(app, ["resume"], input="y\n")
    assert result.exit_code == 0, result.output
    assert store.get_runtime().stopped is False
    assert sorted((t.post_id, t.text, task_id) for t, task_id in queue.enqueued) == [
        ("p1", "停止中に来た1", "p1"),
        ("p2", "停止中に来た2", "p2"),
    ]
    assert len(store.list_pending_mentions()) == 2  # 消すのは返信を終えた replier
    assert "2 件" in result.stdout


# --- unblock ---


def test_unblock_by_name_ignores_case_and_at(store: FirestoreStore) -> None:
    block(store, "200", "SomeOne")
    result = runner.invoke(app, ["unblock", "@someone"])
    assert result.exit_code == 0 and "@SomeOne を解除しました" in result.stdout
    assert store.get_blocked_user("200") is None


def test_unblock_not_found(store: FirestoreStore) -> None:
    block(store, "200", "someone")
    result = runner.invoke(app, ["unblock", "nobody"])
    assert result.exit_code == 1
    assert "見つかりません。引数なしで一覧から選んでください" in result.stderr
    assert store.get_blocked_user("200") is not None


def test_unblock_from_list(store: FirestoreStore) -> None:
    block(store, "200", "older", days_ago=3)
    block(store, "300", "newer", days_ago=1)
    result = runner.invoke(app, ["unblock"], input="2\n")
    assert result.exit_code == 0, result.output
    assert "1. @older" in result.stdout and "3. やめる" in result.stdout
    assert store.get_blocked_user("300") is None and store.get_blocked_user("200") is not None


def test_unblock_list_cancel_and_empty(store: FirestoreStore) -> None:
    assert "いません" in runner.invoke(app, ["unblock"]).stdout
    block(store, "200", "someone")
    assert "解除しませんでした" in runner.invoke(app, ["unblock"], input="2\n").stdout
    assert store.get_blocked_user("200") is not None


# --- status ---


def _fill(store: FirestoreStore) -> None:
    store.update_runtime(
        stopped=True, summary_rate=0.2, x_credit_depleted=True, x_auth_expired=True
    )
    store.set_pending_mention("p1", mention(1))
    block(store, "200", "someone")
    store.increment_x_usage("posts", NOW, 10)  # $0.15
    store.increment_x_usage("notifications", NOW, 20)  # $0.10
    store.set_auto_added(
        "R-X-0001",
        AutoAddedRule(
            rule="盛らない", description="", source="x", added_at=NOW, memo="", enabled=True,
            committed=False,
        ),
    )  # fmt: skip


def test_status_shows_everything(store: FirestoreStore, cost: FakeCostReporter) -> None:
    _fill(store)
    cost.values.append(1.5)
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "状態:停止中",
        "今月の使用額:$1.75(X $0.25、Claude $1.50)",
        "要約を添える確率:0.2",
        "停止中にたまっている件数:1",
        "停止を求めた相手:1 人",
        "未コミットの自動追加:1 件",
        "X のクレジット切れ",
        "X の認証切れ。barubot x-login を打つ",
    ]


def test_status_without_claude_cost(store: FirestoreStore, cost: FakeCostReporter) -> None:
    store.increment_x_usage("reads", NOW, 2)
    cost.values.append(None)
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0
    lines = result.stdout.splitlines()
    assert lines[0] == "状態:動いている"
    assert lines[1] == "今月の使用額:X $0.01(Claude の分は取得できなかった)"
    assert "要約を添える確率:0.3" in lines  # 本番の値がなければ初期値
    assert not any("切れ" in line for line in lines)
    assert not any("通し番号" in line or "次に呼ぶ" in line or "基準額" in line for line in lines)
