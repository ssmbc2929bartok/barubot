"""replier(`/tasks/reply`)と返信1件の流れ。X・AI・GitHub は偽物、Firestore はエミュレータ。"""

import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from google.cloud import firestore

from barubot.generation.errors import GenerationError
from barubot.pipelines.auto_add import anonymize, commit_pending
from barubot.pipelines.replying import ReplierDeps, handle_reply
from barubot.storage.firestore_models import (
    AutoAddedNgTopic,
    AutoAddedRule,
    BlockedUser,
    PendingMention,
    StoppedConversation,
)
from barubot.storage.firestore_store import FirestoreStore, jst_date
from barubot.storage.github import GitHubCommitError
from barubot.storage.tasks import ReplyTask
from barubot.webhook import parts, replier
from barubot.webhook.auth import verify_google_oidc
from barubot.x_client.errors import (
    XAuthExpiredError,
    XCreditDepletedError,
    XPermanentError,
    XTransientError,
)
from tests.fakes.github import FakeAutoCommitter
from tests.fakes.x import FakeXClient, make_post
from tests.generation_helpers import NOW, RoutingGenerator, deps, reply, text

pytestmark = pytest.mark.emulator
BOT, MAIN, OTHER = "900", "100", "200"


def task(
    post_id: str = "p1",
    body: str = "こんにちは",
    *,
    author_id: str = OTHER,
    username: str = "someone",
    name: str = "だれか",
    conversation_id: str = "c1",
    reply_to: str | None = None,
) -> ReplyTask:
    return ReplyTask(
        post_id=post_id,
        text=body,
        author_id=author_id,
        author_username=username,
        author_display_name=name,
        conversation_id=conversation_id,
        in_reply_to_post_id=reply_to,
        received_at=NOW,
    )


class Env:
    def __init__(self, client: firestore.Client) -> None:
        self.store = FirestoreStore(client, 90)
        self.x = FakeXClient()
        self.committer = FakeAutoCommitter()
        self.generator = RoutingGenerator()
        self.before_generation: Callable[[], None] = lambda: None

    def generation(self) -> Any:
        self.before_generation()
        return deps(self.generator)

    @property
    def deps(self) -> ReplierDeps:
        return ReplierDeps(
            store=self.store,
            x=self.x,
            committer=self.committer,
            generation=self.generation,
            summary=lambda: None,
            bot_user_id=BOT,
            main_user_id=MAIN,
            now=lambda: NOW,
        )

    def run(self, t: ReplyTask) -> str:
        return handle_reply(t, self.deps)

    def result(self, post_id: str = "p1") -> str | None:
        log = self.store.get_reply_log(post_id)
        return None if log is None else log.result

    def usage(self) -> Any:
        return self.store.get_x_usage(jst_date(NOW))


@pytest.fixture
def env(firestore_client: firestore.Client) -> Env:
    return Env(firestore_client)


# --- ふつうの返信 ---


def test_normal_reply_reads_target_and_counts(env: Env) -> None:
    env.x.get_post_results.append(make_post("b1", "ばるぼっとの前の発言", author_id=BOT))
    env.generator.add("reply", reply("返したよ"))
    env.x.reply_results.append("r1")

    assert env.run(task(reply_to="b1")) == "replied"
    assert env.x.replies == [("返したよ", "p1")]
    log = env.store.get_reply_log("p1")
    assert log is not None and (log.result, log.reply_post_id) == ("replied", "r1")
    assert "返信先の発言:ばるぼっとの前の発言" in env.generator.of("reply")[0].user
    assert (env.usage().reads, env.usage().replies) == (1, 1)


def test_single_mention_has_no_read(env: Env) -> None:
    env.generator.add("reply", reply("返したよ"))
    assert env.run(task()) == "replied"
    assert env.x.fetched_post_ids == [] and env.usage().reads == 0


def test_deleted_target_still_replies(env: Env) -> None:
    env.x.get_post_results.append(None)
    env.generator.add("reply", reply("返したよ"))
    assert env.run(task(reply_to="b1")) == "replied"
    assert "返信先の発言" not in env.generator.of("reply")[0].user


# --- 二重防止 ---


@pytest.mark.parametrize(
    ("state", "outcome"),
    [("replied", "alreadyDone"), ("gaveUp", "alreadyDone"), ("posting", "alreadyPosting")],
)
def test_finished_or_posting_logs_do_nothing(env: Env, state: str, outcome: str) -> None:
    env.store.create_reply_log("p1", NOW)
    env.store.update_reply_result("p1", state)  # type: ignore[arg-type]
    assert env.run(task()) == outcome
    assert env.x.replies == [] and env.generator.calls == []
    assert env.result() == state


def test_processing_log_proceeds(env: Env) -> None:
    env.store.create_reply_log("p1", NOW)
    env.generator.add("reply", reply("返したよ"))
    assert env.run(task()) == "replied"


def test_transient_failure_after_posting_mark_is_not_retried(env: Env) -> None:
    env.generator.add("reply", reply("返したよ"))
    env.x.reply_results.append(XTransientError("X が 500 を返した", 500))
    with pytest.raises(XTransientError):
        env.run(task())
    assert env.result() == "posting"
    assert env.run(task()) == "alreadyPosting"  # やり直しでは返信しない(CR-09)
    assert len(env.generator.of("reply")) == 1


# --- 停止中 ---


def test_stopped_at_start_goes_to_pending(env: Env) -> None:
    env.store.update_runtime(stopped=True)
    assert env.run(task(reply_to="b1")) == "pending"
    assert env.result() == "processing"
    pending = env.store.get_pending_mention("p1")
    assert pending is not None and pending.in_reply_to_post_id == "b1"
    assert env.generator.calls == [] and env.x.fetched_post_ids == []


def test_stopped_just_before_posting(env: Env) -> None:
    env.generator.add("reply", reply("返したよ"))
    env.before_generation = lambda: env.store.update_runtime(stopped=True)
    assert env.run(task()) == "pending"
    assert env.x.replies == [] and env.result() == "processing"
    assert env.store.get_pending_mention("p1") is not None


def test_pending_is_deleted_after_reply(env: Env) -> None:
    t = task()
    env.store.set_pending_mention(
        "p1", PendingMention.model_validate(t.model_dump(exclude={"post_id"}))
    )
    env.generator.add("reply", reply("返したよ"))
    assert env.run(t) == "replied"
    assert env.store.get_pending_mention("p1") is None


# --- 返信しない相手・会話 ---


def test_blocked_user_gets_no_reply(env: Env) -> None:
    env.store.set_blocked_user(
        OTHER, BlockedUser(username="someone", trigger_post_id="old", created_at=NOW)
    )
    assert env.run(task()) == "blockedUser"
    assert env.result() == "gaveUp" and env.generator.calls == []
    log = env.store.get_reply_log("p1")
    assert log is not None and log.reply_post_id is None


def test_stopped_conversation_gets_no_reply(env: Env) -> None:
    env.store.set_stopped_conversation(
        "c1", StoppedConversation(trigger_post_id="old", created_at=NOW)
    )
    assert env.run(task(author_id=MAIN)) == "stoppedConversation"
    assert env.result() == "gaveUp" and env.x.replies == []


def test_stop_request_blocks_user(env: Env) -> None:
    env.generator.add("reply", reply("わかった", isStopRequest=True))
    assert env.run(task()) == "stopRequest"
    assert env.x.replies == [] and env.result() == "gaveUp"
    blocked = env.store.get_blocked_user(OTHER)
    assert blocked is not None and (blocked.username, blocked.trigger_post_id) == ("someone", "p1")
    env.generator.add("reply", reply("返さないはず"))
    assert env.run(task("p2")) == "blockedUser"


# --- 匂わせ・本気の制止 ---


@pytest.mark.parametrize("author_id", [MAIN, OTHER])
def test_hint_gets_confirmation_from_anyone(env: Env, author_id: str) -> None:
    env.generator.add("reply", reply("まじ?言わんほうがいい?", isHint=True, stopTarget="unknown"))
    assert env.run(task(author_id=author_id)) == "replied"
    assert env.x.replies == [("まじ?言わんほうがいい?", "p1")]
    assert env.store.list_auto_added() == []


def _serious_stop_thread(env: Env, *, hint_error: Exception | None = None) -> None:
    """元の発言(ばるぼっと)→匂わせ(本人)→確認(ばるぼっと)→本気の制止(本人、今回)。"""
    env.x.get_post_results.append(
        make_post("conf", "まじ?", author_id=BOT, in_reply_to_post_id="hint")
    )
    if hint_error is not None:
        env.x.get_post_results.append(hint_error)
        return
    env.x.get_post_results += [
        make_post(
            "hint", "その話はちょっと", author_id=MAIN, author_username="mainuser",
            author_display_name="ほんにん", in_reply_to_post_id="orig",
        ),
        make_post("orig", "ほんにんの会社の話", author_id=BOT),
    ]  # fmt: skip


def _auto_add(target: str, title: str, description: str) -> str:
    return json.dumps(
        {"target": target, "title": title, "description": description}, ensure_ascii=False
    )


def _name_check(title: str, description: str, has_name: bool = False) -> str:
    return json.dumps(
        {"hasName": has_name, "title": title, "description": description}, ensure_ascii=False
    )


def test_serious_stop_from_main_account(env: Env) -> None:
    _serious_stop_thread(env)
    env.generator.add("reply", reply("了解", isSeriousStop=True, stopTarget="ngTopic"))
    env.generator.add(
        "auto_add", _auto_add("ngTopic", "@mainuser の勤め先", "ほんにん の会社のことは話さない")
    )
    env.generator.add("name_check", _name_check("[匿名] の勤め先", "[匿名] の会社のことは話さない"))
    env.generator.add("apology", text("ごめん、もう言わない"))
    env.x.reply_results.append("r1")

    outcome = env.run(
        task(
            body="本当にやめて",
            author_id=MAIN,
            username="mainuser",
            name="ほんにん",
            reply_to="conf",
        )
    )

    assert outcome == "apologized"
    assert env.x.fetched_post_ids == ["conf", "hint", "orig"] and env.usage().reads == 3
    # 会話は古い順に、取り直した2件+確認+今回
    user = env.generator.of("auto_add")[0].user
    assert user.index("ばるぼっと:ほんにんの会社の話") < user.index("本人:その話はちょっと")
    assert user.index("ばるぼっと:まじ?") < user.index("本人:本当にやめて")
    assert "# 振り分けの見立て\nngTopic" in user
    # 照合で伏せた文を検査の AI に確かめさせる
    assert "mainuser" not in env.generator.of("name_check")[0].user
    [(item_id, item)] = env.store.list_auto_added()
    assert item_id == "NG-X-0001" and isinstance(item, AutoAddedNgTopic)
    assert (item.topic, item.description) == ("[匿名] の勤め先", "[匿名] の会社のことは話さない")
    assert item.committed and item.behavior.type == "none" and item.source == "x"
    assert [r.id for r in env.committer.committed] == ["NG-X-0001"]
    # 謝罪は本気の制止のポストへの返信、会話は打ち切り
    assert env.x.replies == [("ごめん、もう言わない", "p1")]
    stopped = env.store.get_stopped_conversation("c1")
    assert stopped is not None and stopped.trigger_post_id == "p1"
    assert env.result() == "replied"
    assert env.run(task("p2", author_id=MAIN, reply_to="r1")) == "stoppedConversation"


def test_name_found_by_check_ai_is_rewritten(env: Env) -> None:
    _serious_stop_thread(env)
    env.generator.add("reply", reply("了解", isSeriousStop=True, stopTarget="unknown"))
    env.generator.add("auto_add", _auto_add("rule", "たろちゃんの話を盛らない", "説明"))
    env.generator.add("name_check", _name_check("[匿名]の話を盛らない", "説明", has_name=True))
    env.generator.add("apology", text("ごめん"))
    assert env.run(task(body="本当にやめて", author_id=MAIN, reply_to="conf")) == "apologized"
    [(item_id, item)] = env.store.list_auto_added()
    assert item_id == "R-X-0001" and isinstance(item, AutoAddedRule)
    assert item.rule == "[匿名]の話を盛らない"
    assert "# 振り分けの見立て\nunknown" in env.generator.of("auto_add")[0].user


def test_serious_stop_from_other_is_normal_reply(env: Env) -> None:
    env.x.get_post_results.append(make_post("conf", "まじ?", author_id=BOT))
    env.generator.add(
        "reply", reply("わかった、気をつける", isSeriousStop=True, stopTarget="ngTopic")
    )
    assert env.run(task(body="本当にやめて", reply_to="conf")) == "replied"
    assert env.store.list_auto_added() == [] and env.store.get_stopped_conversation("c1") is None
    assert env.generator.of("apology") == []


def test_refetch_failure_summarizes_what_was_fetched(env: Env) -> None:
    _serious_stop_thread(env, hint_error=XTransientError("X が 500 を返した", 500))
    env.generator.add("reply", reply("了解", isSeriousStop=True, stopTarget="ngTopic"))
    env.generator.add("auto_add", _auto_add("ngTopic", "話題", "説明"))
    env.generator.add("name_check", _name_check("話題", "説明"))
    env.generator.add("apology", text("ごめん"))
    assert env.run(task(body="本当にやめて", author_id=MAIN, reply_to="conf")) == "apologized"
    user = env.generator.of("auto_add")[0].user
    assert "ばるぼっと:まじ?" in user and "本人:本当にやめて" in user
    assert "その話はちょっと" not in user
    assert len(env.store.list_auto_added()) == 1


def test_commit_failure_leaves_uncommitted_and_is_retried_later(env: Env) -> None:
    _serious_stop_thread(env)
    env.generator.add("reply", reply("了解", isSeriousStop=True, stopTarget="ngTopic"))
    env.generator.add("auto_add", _auto_add("ngTopic", "話題", "説明"))
    env.generator.add("name_check", _name_check("話題", "説明"))
    env.generator.add("apology", text("ごめん"))
    env.committer.errors.append(GitHubCommitError("GitHub が 500 を返した"))
    assert env.run(task(body="本当にやめて", author_id=MAIN, reply_to="conf")) == "apologized"
    [(_, item)] = env.store.list_auto_added()
    assert item.committed is False

    assert commit_pending(env.store, env.committer) == ["NG-X-0001"]
    item_after = env.store.get_auto_added("NG-X-0001")
    assert item_after is not None and item_after.committed


def test_retry_after_auto_add_does_not_add_twice(env: Env) -> None:
    _serious_stop_thread(env)
    env.generator.add("reply", reply("了解", isSeriousStop=True, stopTarget="ngTopic"))
    env.generator.add("auto_add", _auto_add("ngTopic", "話題", "説明"))
    env.generator.add("name_check", _name_check("話題", "説明"))
    env.generator.add("apology", GenerationError("Claude が落ちた"))
    t = task(body="本当にやめて", author_id=MAIN, reply_to="conf")
    with pytest.raises(GenerationError):
        env.run(t)

    _serious_stop_thread(env)
    env.generator.add("reply", reply("了解", isSeriousStop=True, stopTarget="ngTopic"))
    env.generator.add("apology", text("ごめん"))
    assert env.run(t) == "apologized"
    assert [i for i, _ in env.store.list_auto_added()] == ["NG-X-0001"]
    assert len(env.generator.of("auto_add")) == 1


def test_auto_added_ids_follow_max_per_prefix(env: Env) -> None:
    def ng(item_id: str) -> AutoAddedNgTopic:
        return AutoAddedNgTopic.model_validate(
            {"topic": item_id, "description": "", "behavior": {"type": "none", "text": None},
             "source": "x", "addedAt": NOW, "memo": "", "enabled": True, "committed": True}
        )  # fmt: skip

    env.store.set_auto_added("NG-X-0005", ng("NG-X-0005"))
    assert env.store.add_auto_added("NG-X-", ng) == "NG-X-0006"
    assert env.store.add_auto_added("NG-X-", ng) == "NG-X-0007"


def test_anonymize_replaces_names_and_mentions() -> None:
    assert anonymize("@MainUser と mainuser とほんにん", ["mainuser", "ほんにん", "x"]) == (
        "[匿名] と [匿名] と[匿名]"
    )


# --- X の失敗 ---


@pytest.mark.parametrize("status", [400, 403, 404])
def test_permanent_errors_give_up(env: Env, status: int) -> None:
    env.generator.add("reply", reply("返したよ"))
    env.x.reply_results.append(XPermanentError("X が断った", status))
    assert env.run(task()) == "gaveUp"
    assert env.result() == "gaveUp"


@pytest.mark.parametrize("status", [429, 500, 503])
def test_transient_errors_are_raised(env: Env, status: int) -> None:
    env.generator.add("reply", reply("返したよ"))
    env.x.reply_results.append(XTransientError("X が失敗した", status))
    with pytest.raises(XTransientError):
        env.run(task())


def test_credit_depleted_flag_is_set_and_cleared(env: Env) -> None:
    env.generator.add("reply", reply("返したよ"), reply("返したよ"))
    env.x.reply_results.append(XCreditDepletedError("クレジット不足", 402))
    with pytest.raises(XCreditDepletedError):
        env.run(task())
    assert env.store.get_runtime().x_credit_depleted is True
    assert env.run(task("p2")) == "replied"
    assert env.store.get_runtime().x_credit_depleted is False


def test_auth_expired_sets_flag(env: Env) -> None:
    env.x.get_post_results.append(XAuthExpiredError("リフレッシュトークンが通らない"))
    with pytest.raises(XAuthExpiredError):
        env.run(task(reply_to="b1"))
    assert env.store.get_runtime().x_auth_expired is True


# --- 入口 ---


@pytest.fixture
def client(env: Env, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(parts, "make_replier_deps", lambda: env.deps)
    replier.app.dependency_overrides[verify_google_oidc] = lambda: None
    return TestClient(replier.app)


@pytest.fixture(autouse=True)
def _clear_overrides() -> Any:
    yield
    replier.app.dependency_overrides.clear()


def test_endpoint_status_only(client: TestClient, env: Env) -> None:
    env.generator.add("reply", reply("返したよ"))
    body = task().model_dump_json(by_alias=True)
    response = client.post("/tasks/reply", content=body)
    assert (response.status_code, response.content) == (204, b"")

    env.generator.add("reply", GenerationError("Claude が落ちた"))
    response = client.post("/tasks/reply", content=task("p2").model_dump_json(by_alias=True))
    assert (response.status_code, response.content) == (500, b"")

    assert client.post("/tasks/reply", content=b'{"postId": ""}').status_code == 400


def test_endpoint_requires_oidc(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parts, "make_replier_deps", lambda: env.deps)
    response = TestClient(replier.app).post(
        "/tasks/reply", content=task().model_dump_json(by_alias=True)
    )
    assert response.status_code == 403
    assert env.generator.calls == []
