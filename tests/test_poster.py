"""poster(`/jobs/post`・`/jobs/fetch-posts`・`/jobs/fetch-blog`)。

X・AI・Admin API・GitHub・ブログは偽物、Firestore はエミュレータ。
日付は 2026-12-30 21:00(日本時間)に固定。
"""

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from google.cloud import firestore

from barubot.pipelines.auto_add import commit_pending
from barubot.pipelines.blog_chunks import add_new_blog_articles
from barubot.pipelines.budget import MonthlyCost, over_pace, pace_limit_usd
from barubot.pipelines.generation_data import Summary
from barubot.pipelines.latest_posts import FetchDeps, fetch_latest_posts
from barubot.pipelines.posting import PosterDeps, run_post
from barubot.storage.blog_source import BlogArticle
from barubot.storage.config import load_config
from barubot.storage.data_files import dumps_records
from barubot.storage.firestore_models import AutoAddedNgTopic, BlogChunk, PastPost
from barubot.storage.firestore_store import FirestoreStore, jst_date
from barubot.storage.github import GitHubCommitError
from barubot.webhook import parts, poster
from barubot.webhook.auth import verify_google_oidc
from barubot.x_client.errors import XCreditDepletedError
from tests.fakes.admin_cost import FakeCostReporter
from tests.fakes.github import FakeAutoCommitter
from tests.fakes.voyage import FakeEmbedder
from tests.fakes.x import FakeXClient, make_post
from tests.generation_helpers import NOW, RoutingGenerator, answer, deps, failed, text
from tests.test_blog_chunks import FakeBlogSource

pytestmark = pytest.mark.emulator
MAIN_ID = "100"
LIMIT = pace_limit_usd(load_config().budget, NOW)  # 20*30/31+4


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir()
    answers = [answer(n) for n in range(1, 301)]
    (tmp_path / "data" / "answers.json").write_text(dumps_records(answers), encoding="utf-8")
    return tmp_path


class Env:
    def __init__(self, client: firestore.Client, root: Path) -> None:
        self.store = FirestoreStore(client, 90)
        self.x = FakeXClient()
        self.cost = FakeCostReporter()
        self.generator = RoutingGenerator()
        self.embedder = FakeEmbedder()
        self.committer = FakeAutoCommitter()
        self.blog = FakeBlogSource([])
        self.summary: Summary | None = None
        self.summary_requested = 0
        self.config = load_config()
        self.root = root
        self.rng = random.Random(7)

    def _summary(self) -> Summary | None:
        self.summary_requested += 1
        return self.summary

    @property
    def post_deps(self) -> PosterDeps:
        return PosterDeps(
            store=self.store,
            x=self.x,
            cost=self.cost,
            generation=lambda: deps(self.generator),
            summary=self._summary,
            config=self.config,
            main_username="mainuser",
            now=lambda: NOW,
            rng=self.rng,
            root=self.root,
        )

    @property
    def fetch_deps(self) -> FetchDeps:
        return FetchDeps(
            store=self.store,
            x=self.x,
            embedder=self.embedder,
            main_user_id=MAIN_ID,
            now=lambda: NOW,
        )

    def post(self, schedule: str = "2026-12-30T12:30:00Z", claude: float | None = 0.0) -> str:
        self.cost.values.append(claude)
        return run_post(self.post_deps, schedule)

    def mention(self, on: bool) -> None:
        self.config = self.config.model_copy(
            update={"call": self.config.call.model_copy(update={"mention": on})}
        )


@pytest.fixture
def env(firestore_client: firestore.Client, root: Path) -> Env:
    return Env(firestore_client, root)


# --- 雑談投稿:止める条件 ---


def test_posts_and_counts(env: Env) -> None:
    env.store.update_runtime(post_count=3, next_call_at=30)
    env.generator.add("post", text("今日はいい天気"))
    assert env.post() == "posted"
    assert env.x.posts == ["今日はいい天気"]
    runtime = env.store.get_runtime()
    assert (runtime.post_count, runtime.next_call_at) == (4, 30)
    assert runtime.last_post_schedule_time == "2026-12-30T12:30:00Z"
    assert env.store.get_x_usage(jst_date(NOW)).posts == 1


def test_stopped_does_not_post(env: Env) -> None:
    env.store.update_runtime(stopped=True)
    assert env.post() == "stopped"
    assert env.x.posts == [] and env.generator.calls == []


def test_init_not_done_does_not_post(env: Env, root: Path) -> None:
    answers = [answer(n) for n in range(1, 300)]
    (root / "data" / "answers.json").write_text(dumps_records(answers), encoding="utf-8")
    assert env.post() == "initNotDone"
    assert env.generator.calls == []


def test_same_schedule_time_is_not_posted_twice(env: Env) -> None:
    env.store.update_runtime(next_call_at=30)
    env.generator.add("post", text("一回目"), text("二回目"))
    assert env.post("2026-12-30T12:30:00Z") == "posted"
    assert env.post("2026-12-30T12:30:00Z") == "alreadyPosted"
    assert env.post("2026-12-30T21:30:00Z") == "posted"
    assert env.x.posts == ["一回目", "二回目"]


# --- 予算 ---


def test_budget_boundary_exact_posts_over_rests(env: Env) -> None:
    env.store.update_runtime(next_call_at=30)
    env.store.increment_x_usage("posts", NOW, 10)  # $0.15
    env.store.increment_x_usage("reads", NOW, 20)  # $0.10
    x_usd = 0.25
    env.generator.add("post", text("ちょうどなら投稿"))
    assert env.post("a", claude=LIMIT - x_usd) == "posted"
    assert env.post("b", claude=LIMIT - x_usd + 0.01) == "overBudget"


def test_last_month_usage_is_not_counted(env: Env) -> None:
    env.store.update_runtime(next_call_at=30)
    env.store.increment_x_usage("posts", NOW - timedelta(days=31), 100_000)
    env.generator.add("post", text("先月の分は数えない"))
    assert env.post() == "posted"


def test_admin_api_failure_skips_budget_check(env: Env) -> None:
    env.store.update_runtime(next_call_at=30)
    env.store.increment_x_usage("posts", NOW, 100_000)  # X だけで大きく超えている
    env.generator.add("post", text("判定しない"))
    assert env.post(claude=None) == "posted"


@pytest.mark.parametrize(
    ("year", "month", "days"), [(2027, 2, 28), (2028, 2, 29), (2027, 4, 30), (2026, 12, 31)]
)
def test_pace_limit_by_month_length(year: int, month: int, days: int) -> None:
    config = load_config().budget
    moment = datetime(year, month, 14, 3, 0, tzinfo=UTC)  # 日本時間の14日12時
    assert pace_limit_usd(config, moment) == pytest.approx(20 * 14 / days + 20 * 0.2)
    limit = pace_limit_usd(config, moment)
    assert not over_pace(MonthlyCost(x_usd=1.0, claude_usd=limit - 1.0), config, moment)
    assert over_pace(MonthlyCost(x_usd=1.0, claude_usd=limit - 0.99), config, moment)


def test_month_boundary_is_jst() -> None:
    config = load_config().budget
    # UTC の 1/31 15:00 は日本時間の 2/1 0:00(2月の1日目)
    assert pace_limit_usd(config, datetime(2027, 1, 31, 15, 0, tzinfo=UTC)) == pytest.approx(
        20 * 1 / 28 + 4
    )


# --- 呼ぶ回 ---


@pytest.mark.parametrize(("mention", "prefix"), [(False, ""), (True, "@mainuser ")])
def test_call_post(env: Env, mention: bool, prefix: str) -> None:
    env.mention(mention)
    env.store.update_runtime(post_count=24, next_call_at=25, summary_rate=1.0)
    env.summary = Summary(text="要約の本文", approved=True)
    env.generator.add("call", text("ばる〜、元気?"))
    assert env.post() == "posted"
    assert env.x.posts == [f"{prefix}ばる〜、元気?"]
    assert env.summary_requested == 0  # 呼ぶ回は要約を添えない
    runtime = env.store.get_runtime()
    assert runtime.post_count == 25
    assert runtime.next_call_at is not None and 25 + 25 <= runtime.next_call_at <= 25 + 35
    assert "@" not in env.generator.of("call")[0].user.split("# 呼び名")[1]


def test_call_is_carried_over_when_not_posted(env: Env) -> None:
    env.store.update_runtime(post_count=24, next_call_at=25)
    attempts = load_config().regenerate.max_retries + 1
    env.generator.add("call", *[text("ダメな文")] * attempts)
    env.generator.add("check", *[failed("悪い例", "badExample")] * attempts)
    assert env.post("a") == "skipped"
    runtime = env.store.get_runtime()
    assert (runtime.post_count, runtime.next_call_at) == (24, 25)
    assert runtime.last_post_schedule_time is None and env.x.posts == []

    env.generator.add("call", text("ばる〜"))
    assert env.post("b") == "posted"  # 次の回に持ち越して呼ぶ
    assert env.store.get_runtime().post_count == 25


def test_first_post_decides_next_call(env: Env) -> None:
    env.generator.add("post", text("はじめての投稿"))
    assert env.post() == "posted"
    runtime = env.store.get_runtime()
    assert runtime.next_call_at is not None and 25 <= runtime.next_call_at <= 35
    assert runtime.post_count == 1


def test_mention_counts_toward_length(env: Env) -> None:
    env.mention(True)
    env.store.update_runtime(post_count=0, next_call_at=1)
    long_text = "あ" * 138  # 276。メンション(10)を足すと 286 で超える
    env.generator.add("call", text(long_text), text("ばる〜"))
    assert env.post() == "posted"
    assert env.x.posts == ["@mainuser ばる〜"]
    assert "先頭のメンションを含めて 286/280" in env.generator.of("call")[1].user


# --- 要約の確率 ---


@pytest.mark.parametrize(
    ("rate", "approved", "attached"), [(1.0, True, True), (0.0, True, False), (1.0, False, False)]
)
def test_summary_rate_and_approval(env: Env, rate: float, approved: bool, attached: bool) -> None:
    env.store.update_runtime(next_call_at=30, summary_rate=rate)
    env.summary = Summary(text="今月はラーメンの話が多い", approved=approved)
    env.generator.add("post", text("投稿"))
    assert env.post() == "posted"
    assert ("今月はラーメンの話が多い" in env.generator.of("post")[0].user) is attached


def test_summary_rate_defaults_to_config(env: Env) -> None:
    env.store.update_runtime(next_call_at=1000)
    env.summary = Summary(text="要約X", approved=True)
    attached = 0
    for i in range(40):
        env.generator.add("post", text(f"投稿{i}"))
        env.post(f"t{i}")
        attached += "要約X" in env.generator.of("post")[-1].user
    assert 4 <= attached <= 22  # 初期値 0.3 で 40 回(seed を固定しているので毎回同じ)


# --- X の印 ---


def test_credit_flag_set_and_cleared(env: Env) -> None:
    env.store.update_runtime(next_call_at=30)
    env.generator.add("post", text("一"), text("二"))
    env.x.post_results.append(XCreditDepletedError("クレジット不足", 402))
    with pytest.raises(XCreditDepletedError):
        env.post("a")
    assert env.store.get_runtime().x_credit_depleted is True
    assert env.store.get_runtime().post_count is None  # 投稿できなかった回は数えない
    assert env.post("b") == "posted"
    assert env.store.get_runtime().x_credit_depleted is False


# --- 最新ポスト ---


def _past() -> PastPost:
    return PastPost(
        text="前の投稿", posted_at=NOW - timedelta(days=1), embedding=[0.1] * 1024, source="archive"
    )


def test_fetch_only_new_regular_posts(env: Env) -> None:
    env.store.update_runtime(last_fetched_post_id="100")
    env.x.user_posts_results.append(
        [
            make_post("105", "新しい投稿 https://t.co/abc", author_id=MAIN_ID, created_at=NOW),
            make_post("104", "引用", author_id=MAIN_ID, is_quote=True),
            make_post("103", "https://t.co/only", author_id=MAIN_ID),
        ]
    )
    assert fetch_latest_posts(env.fetch_deps) == 1
    assert env.x.user_posts_calls == [(MAIN_ID, "100", None)]
    stored = env.store.get_past_post("105")
    assert stored is not None and (stored.text, stored.source) == ("新しい投稿", "latest")
    assert env.store.get_past_post("104") is None and env.store.get_past_post("103") is None
    assert env.store.get_runtime().last_fetched_post_id == "105"
    assert env.store.get_x_usage(jst_date(NOW)).reads == 3


def test_fetch_nothing_new_changes_nothing(env: Env) -> None:
    env.store.update_runtime(last_fetched_post_id="100")
    assert fetch_latest_posts(env.fetch_deps) == 0
    assert env.store.get_runtime().last_fetched_post_id == "100"
    assert env.store.get_x_usage(jst_date(NOW)).reads == 0


def test_first_fetch_starts_from_newest_past_post(env: Env) -> None:
    env.store.set_past_post("50", _past())
    fetch_latest_posts(env.fetch_deps)
    assert env.x.user_posts_calls == [(MAIN_ID, "50", None)]


def test_first_fetch_without_past_posts_reads_one_page(env: Env) -> None:
    env.x.user_posts_results.append([make_post("7", "最初", author_id=MAIN_ID, created_at=NOW)])
    assert fetch_latest_posts(env.fetch_deps) == 1
    assert env.x.user_posts_calls == [(MAIN_ID, None, 1)]
    assert env.store.get_runtime().last_fetched_post_id == "7"


# --- ブログと未コミット分 ---


def test_blog_adds_only_new_articles(env: Env) -> None:
    env.store.add_blog_chunk(
        BlogChunk(
            text="前の記事",
            embedding=[0.1] * 1024,
            article_url="https://b/1",
            heading="一",
            order=0,
        )
    )
    env.blog = FakeBlogSource(
        [
            BlogArticle("一(更新済み)", "https://b/1", "<p>変わった本文</p>"),
            BlogArticle("二", "https://b/2", "<p>前</p><h2>H</h2><p>後</p>"),
        ]
    )
    assert add_new_blog_articles(env.blog, env.embedder, env.store) == (1, 2)
    chunks = sorted((c.article_url, c.heading, c.text) for _, c in env.store.list_blog_chunks())
    assert chunks == [
        ("https://b/1", "一", "前の記事"),
        ("https://b/2", "H", "後"),
        ("https://b/2", "二", "前"),
    ]


def _uncommitted(n: int) -> AutoAddedNgTopic:
    return AutoAddedNgTopic.model_validate(
        {"topic": f"話題{n}", "description": "", "behavior": {"type": "none", "text": None},
         "source": "x", "addedAt": NOW, "memo": "", "enabled": True, "committed": False}
    )  # fmt: skip


def test_commit_pending_stops_at_first_failure(env: Env) -> None:
    for n in (1, 2, 3):
        env.store.set_auto_added(f"NG-X-{n:04d}", _uncommitted(n))
    env.committer.errors += [None, GitHubCommitError("GitHub が 500 を返した")]
    assert commit_pending(env.store, env.committer) == ["NG-X-0001"]
    state = {i: item.committed for i, item in env.store.list_auto_added()}
    assert state == {"NG-X-0001": True, "NG-X-0002": False, "NG-X-0003": False}
    assert commit_pending(env.store, env.committer) == ["NG-X-0002", "NG-X-0003"]


# --- 入口 ---


@pytest.fixture
def client(env: Env, monkeypatch: pytest.MonkeyPatch) -> Any:
    def make() -> parts.PosterParts:
        return parts.PosterParts(
            post=env.post_deps,
            fetch=env.fetch_deps,
            blog=env.blog,
            embedder=env.embedder,
            store=env.store,
            committer=env.committer,
        )

    monkeypatch.setattr(parts, "make_poster_parts", make)
    poster.app.dependency_overrides[verify_google_oidc] = lambda: None
    yield TestClient(poster.app)
    poster.app.dependency_overrides.clear()


def test_post_endpoint_uses_schedule_header(client: TestClient, env: Env) -> None:
    env.store.update_runtime(next_call_at=30)
    env.generator.add("post", text("投稿"))
    env.cost.values += [0.0, 0.0]
    header = {"X-CloudScheduler-ScheduleTime": "2026-12-30T12:30:00Z"}
    first = client.post("/jobs/post", headers=header)
    assert (first.status_code, first.content) == (204, b"")
    assert client.post("/jobs/post", headers=header).status_code == 204
    assert env.x.posts == ["投稿"]  # 同じ予定時刻のやり直しは投稿しない


def test_post_endpoint_without_header_uses_now(client: TestClient, env: Env) -> None:
    env.store.update_runtime(next_call_at=30, last_post_schedule_time="2026-12-30T12:30:00Z")
    env.generator.add("post", text("手で呼んだ"))
    env.cost.values.append(0.0)
    assert client.post("/jobs/post").status_code == 204
    assert env.store.get_runtime().last_post_schedule_time == NOW.isoformat()


def test_post_endpoint_failure_is_500(client: TestClient, env: Env) -> None:
    env.store.update_runtime(next_call_at=30)
    env.cost.values.append(0.0)
    env.generator.add("post", RuntimeError("Claude が落ちた"))
    response = client.post("/jobs/post")
    assert (response.status_code, response.content) == (500, b"")


def test_fetch_jobs_run_while_stopped(client: TestClient, env: Env) -> None:
    env.store.update_runtime(stopped=True, last_fetched_post_id="1")
    env.x.user_posts_results.append(
        [make_post("2", "停止中も取る", author_id=MAIN_ID, created_at=NOW)]
    )
    env.blog = FakeBlogSource([BlogArticle("新", "https://b/9", "<p>本文</p>")])
    env.store.set_auto_added("NG-X-0001", _uncommitted(1))
    assert client.post("/jobs/fetch-posts").status_code == 204
    assert client.post("/jobs/fetch-blog").status_code == 204
    assert env.store.get_past_post("2") is not None
    assert [c.article_url for _, c in env.store.list_blog_chunks()] == ["https://b/9"]
    item = env.store.get_auto_added("NG-X-0001")
    assert item is not None and item.committed


def test_fetch_blog_succeeds_even_if_commit_fails(client: TestClient, env: Env) -> None:
    env.store.set_auto_added("NG-X-0001", _uncommitted(1))
    env.committer.errors.append(GitHubCommitError("GitHub が落ちた"))
    env.blog = FakeBlogSource([BlogArticle("新", "https://b/9", "<p>本文</p>")])
    assert client.post("/jobs/fetch-blog").status_code == 204
    assert len(env.store.list_blog_chunks()) == 1


def test_jobs_require_oidc(env: Env) -> None:
    client = TestClient(poster.app)
    for path in ("/jobs/post", "/jobs/fetch-posts", "/jobs/fetch-blog"):
        assert client.post(path).status_code == 403
