"""deploy:前の確かめ、Cloud Scheduler の式、ビルドとデプロイ、サービスごとの import。

gcloud・git の子プロセスは差し替える(本物の Google Cloud には触らない)。
"""

import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from barubot.commands import deploy, parts
from barubot.commands.cli import app
from barubot.storage.check_results import CheckSummary, write_check_summary
from barubot.storage.config import load_config
from barubot.storage.data_files import dumps_records
from tests.fakes.bucket import FakeBucket
from tests.generation_helpers import NOW, answer

REPO = Path(__file__).resolve().parent.parent
runner = CliRunner()

FOLDERS = {
    "receiver": ["webhook", "storage"],
    "replier": ["webhook", "storage", "pipelines", "generation", "retrieval", "x_client"],
    "poster": ["webhook", "storage", "pipelines", "generation", "retrieval", "x_client"],
    "summarizer": ["webhook", "storage", "pipelines", "generation"],
}


# --- Cloud Scheduler の式 ---


def test_default_config_jobs() -> None:
    jobs = {
        job.name: (job.cron, job.service, job.path) for job in deploy.scheduler_jobs(load_config())
    }
    assert jobs == {
        "barubot-post": ("30 12,21 * * *", "poster", "/jobs/post"),
        "barubot-fetch-posts": ("5 */1 * * *", "poster", "/jobs/fetch-posts"),
        "barubot-fetch-blog": ("0 4 * * *", "poster", "/jobs/fetch-blog"),
        "barubot-summary": ("0 5 1 */1 *", "summarizer", "/jobs/summary"),
    }


def test_post_times_with_different_minutes_split_jobs() -> None:
    jobs = deploy.post_jobs(["12:30", "21:30", "08:05"])
    assert [(j.name, j.cron) for j in jobs] == [
        ("barubot-post-m05", "5 8 * * *"),
        ("barubot-post-m30", "30 12,21 * * *"),
    ]


@pytest.mark.parametrize(
    ("minutes", "cron"), [(15, "*/15 * * * *"), (30, "*/30 * * * *"), (120, "5 */2 * * *")]
)
def test_fetch_posts_cron(minutes: int, cron: str) -> None:
    assert deploy.fetch_posts_cron(minutes) == cron


@pytest.mark.parametrize(("hours", "cron"), [(24, "0 4 * * *"), (6, "0 */6 * * *")])
def test_fetch_blog_cron(hours: int, cron: str) -> None:
    assert deploy.fetch_blog_cron(hours) == cron


@pytest.mark.parametrize(
    ("convert", "value"),
    [
        (deploy.fetch_posts_cron, 45),
        (deploy.fetch_posts_cron, 90),
        (deploy.fetch_blog_cron, 36),
        (deploy.fetch_blog_cron, 5),
        (deploy.summary_cron, 5),
    ],
)
def test_unrepresentable_values(convert: Any, value: int) -> None:
    with pytest.raises(deploy.DeployConfigError):
        convert(value)


def test_summary_cron() -> None:
    assert deploy.summary_cron(3) == "0 5 1 */3 *"


# --- 子プロセスの偽物 ---


class FakeRun:
    """gcloud・git の偽物。呼ばれた引数を記録する。"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.behind_main = False
        self.dirty = False
        self.fail_deploy: set[str] = set()
        self.existing: set[str] = {"barubot-replier", "barubot-poster", "barubot-summarizer"}
        self.jobs: set[str] = set()

    def __call__(
        self, args: Sequence[str], cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        args = list(args)
        self.calls.append(args)

        def done(code: int = 0, out: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, code, out, "失敗した" if code else "")

        if args[:2] == ["git", "merge-base"]:
            return done(1 if self.behind_main else 0)
        if args[:2] == ["git", "status"]:
            return done(0, " M data/answers.json\n" if self.dirty else "")
        if args[:2] == ["git", "rev-parse"]:
            return done(0, "abc1234\n")
        if args[:4] == ["gcloud", "run", "services", "describe"]:
            name = args[4]
            return done(0, f"https://{name}-1.run.app\n") if name in self.existing else done(1)
        if args[:3] == ["gcloud", "run", "deploy"]:
            if args[3] in self.fail_deploy:
                return done(1)
            self.existing.add(args[3])
            return done()
        if args[:4] == ["gcloud", "scheduler", "jobs", "describe"]:
            return done(0 if args[4] in self.jobs else 1)
        return done()

    def find(self, *prefix: str) -> list[list[str]]:
        return [c for c in self.calls if c[: len(prefix)] == list(prefix)]


ENV = {
    "GCP_PROJECT_ID": "proj", "BARUBOT_BUCKET": "bkt", "BARUBOT_INVOKER_SA": "inv@proj.iam",
    "X_BOT_USER_ID": "900", "X_MAIN_USER_ID": "100", "X_MAIN_USERNAME": "mainuser",
    "GITHUB_REPOSITORY": "o/r", "ANTHROPIC_API_KEY_ID": "apikey_1",
}  # fmt: skip


def _passed(bucket: FakeBucket, ok: bool = True) -> None:
    write_check_summary(
        bucket,
        CheckSummary(
            checked_at=NOW, post_count=200, post_ng=0 if ok else 5, reply_count=200, reply_ng=0,
            skipped=0, ng_bad_example_ids=[], passed=ok,
        ),
    )  # fmt: skip


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    (tmp_path / "data").mkdir()
    answers = [answer(n) for n in range(1, 301)]
    (tmp_path / "data" / "answers.json").write_text(dumps_records(answers), encoding="utf-8")
    shutil.copy(REPO / "config.toml", tmp_path / "config.toml")
    monkeypatch.setenv("BARUBOT_ROOT", str(tmp_path))
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    fake = FakeRun()
    monkeypatch.setattr(deploy, "run", fake)
    bucket = FakeBucket()
    _passed(bucket)
    monkeypatch.setattr(parts, "make_bucket", lambda: bucket)
    monkeypatch.setattr(parts, "make_embedder", lambda: object())
    monkeypatch.setattr(parts, "make_firestore_store", lambda: object())
    synced: list[int] = []
    monkeypatch.setattr(
        deploy, "sync_answer_embeddings", lambda answers, *rest: synced.append(len(answers))
    )
    return {"run": fake, "bucket": bucket, "root": tmp_path, "synced": synced}


# --- 前の確かめ ---


def test_deploy_all_services(env: dict[str, Any]) -> None:
    result = runner.invoke(app, ["deploy"])
    assert result.exit_code == 0, result.output
    fake: FakeRun = env["run"]
    assert env["synced"] == [300]
    assert [c[3] for c in fake.find("gcloud", "run", "deploy")] == [
        "barubot-replier", "barubot-poster", "barubot-summarizer", "barubot-receiver",
    ]  # fmt: skip
    receiver = fake.find("gcloud", "run", "deploy", "barubot-receiver")[0]
    assert "--allow-unauthenticated" in receiver
    assert (
        "BARUBOT_REPLIER_URL=https://barubot-replier-1.run.app"
        in receiver[receiver.index("--set-env-vars") + 1]
    )
    assert receiver[receiver.index("--set-secrets") + 1] == "X_CLIENT_SECRET=X_CLIENT_SECRET:latest"
    summarizer = fake.find("gcloud", "run", "deploy", "barubot-summarizer")[0]
    assert summarizer[summarizer.index("--timeout") + 1] == "900"
    assert "--no-allow-unauthenticated" in summarizer
    assert (
        "BARUBOT_AUDIENCE=https://barubot-summarizer-1.run.app"
        in summarizer[summarizer.index("--set-env-vars") + 1]
    )
    for call in fake.find("gcloud", "run", "deploy"):
        assert call[call.index("--min-instances") + 1] == "0"
        assert call[call.index("--memory") + 1] == "512Mi"
        assert call[call.index("--concurrency") + 1] == "80"
        assert call[call.index("--image") + 1].endswith(
            f"/barubot/{call[3].removeprefix('barubot-')}:abc1234"
        )
    builds = fake.find("gcloud", "builds", "submit")
    assert len(builds) == 4
    jobs = {c[5]: c for c in fake.find("gcloud", "scheduler", "jobs", "create", "http")}
    assert set(jobs) == {
        "barubot-post",
        "barubot-fetch-posts",
        "barubot-fetch-blog",
        "barubot-summary",
    }
    post = jobs["barubot-post"]
    assert post[post.index("--schedule") + 1] == "30 12,21 * * *"
    assert post[post.index("--time-zone") + 1] == "Asia/Tokyo"
    assert post[post.index("--uri") + 1] == "https://barubot-poster-1.run.app/jobs/post"
    assert post[post.index("--max-retry-attempts") + 1] == "5"
    assert post[post.index("--min-backoff") + 1] == "60s" == post[post.index("--max-backoff") + 1]
    assert jobs["barubot-summary"][jobs["barubot-summary"].index("--uri") + 1].startswith(
        "https://barubot-summarizer-1.run.app"
    )


def test_existing_jobs_are_updated(env: dict[str, Any]) -> None:
    fake: FakeRun = env["run"]
    fake.jobs = {"barubot-post"}
    assert runner.invoke(app, ["deploy", "receiver"]).exit_code == 0
    assert [c[5] for c in fake.find("gcloud", "scheduler", "jobs", "update", "http")] == [
        "barubot-post"
    ]


def test_deploy_one_service(env: dict[str, Any]) -> None:
    result = runner.invoke(app, ["deploy", "receiver"])
    assert result.exit_code == 0, result.output
    assert [c[3] for c in env["run"].find("gcloud", "run", "deploy")] == ["barubot-receiver"]


def test_unknown_service(env: dict[str, Any]) -> None:
    assert runner.invoke(app, ["deploy", "web"]).exit_code == 1


def test_failure_continues_and_is_reported(env: dict[str, Any]) -> None:
    fake: FakeRun = env["run"]
    fake.fail_deploy = {"barubot-poster"}
    result = runner.invoke(app, ["deploy"])
    assert result.exit_code == 1
    assert [c[3] for c in fake.find("gcloud", "run", "deploy")] == [
        "barubot-replier", "barubot-poster", "barubot-summarizer", "barubot-receiver",
    ]  # fmt: skip
    assert "失敗したもの:barubot-poster" in result.stderr


def test_first_deploy_sets_audience_after(env: dict[str, Any]) -> None:
    fake: FakeRun = env["run"]
    fake.existing = {"barubot-poster"}  # summarizer だけ初めて
    assert runner.invoke(app, ["deploy", "summarizer"]).exit_code == 0
    [update] = fake.find("gcloud", "run", "services", "update")
    assert update[-1] == "BARUBOT_AUDIENCE=https://barubot-summarizer-1.run.app"


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        (lambda e: setattr(e["run"], "behind_main", True), "main より古い"),
        (lambda e: setattr(e["run"], "dirty", True), "コミットしていない変更"),
        (
            lambda e: (e["root"] / "data" / "answers.json").write_text(
                dumps_records([answer(n) for n in range(1, 300)]), encoding="utf-8"
            ),
            "300件に足りない",
        ),
        (lambda e: _passed(e["bucket"], ok=False), "ローカル検査が合格でない"),
    ],
)
def test_prechecks_stop_deploy(env: dict[str, Any], setup: Any, message: str) -> None:
    setup(env)
    result = runner.invoke(app, ["deploy"])
    assert result.exit_code == 1 and message in result.stderr
    assert env["run"].find("gcloud", "run", "deploy") == [] and env["synced"] == []


def test_no_check_at_all_stops(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parts, "make_bucket", FakeBucket)
    result = runner.invoke(app, ["deploy"])
    assert result.exit_code == 1 and "検査をしていない" in result.stderr


def test_unrepresentable_config_stops(env: dict[str, Any]) -> None:
    config = env["root"] / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "fetch_interval_minutes = 60", "fetch_interval_minutes = 45"
        ),
        encoding="utf-8",
    )
    result = runner.invoke(app, ["deploy"])
    assert result.exit_code == 1 and "式に直せない" in result.stderr
    assert env["run"].calls == []


# --- サービスごとのフォルダだけで import できる ---


def test_dockerfiles_copy_only_listed_folders() -> None:
    for service, folders in FOLDERS.items():
        text = (REPO / f"Dockerfile.{service}").read_text(encoding="utf-8")
        copied = re.findall(r"^COPY src/barubot/(\w+) src/barubot/\1$", text, re.MULTILINE)
        assert copied == folders, service
        assert "python:3.15-slim" in text and "uv sync --frozen --no-dev" in text
        for shared in ("config.toml", "data", "persona", "src/barubot/generation/prompts"):
            assert f"COPY {shared}" in text


@pytest.mark.parametrize("service", list(FOLDERS))
def test_service_imports_with_only_its_folders(service: str, tmp_path: Path) -> None:
    package = tmp_path / "src" / "barubot"
    package.mkdir(parents=True)
    shutil.copy(REPO / "src" / "barubot" / "__init__.py", package / "__init__.py")
    for folder in FOLDERS[service]:
        shutil.copytree(REPO / "src" / "barubot" / folder, package / folder)
    shutil.copytree(
        REPO / "src" / "barubot" / "generation" / "prompts",
        package / "generation" / "prompts",
        dirs_exist_ok=True,
    )
    code = (
        "import sys; sys.path[:] = [p for p in sys.path if 'barubot/src' not in p and "
        "not p.endswith('/src')]; sys.path.insert(0, sys.argv[1]); "
        f"import barubot.webhook.{service} as m; assert m.__file__.startswith(sys.argv[1]); m.app"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(tmp_path / "src")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr


def test_jobs_for_missing_service_are_reported(env: dict[str, Any]) -> None:
    fake: FakeRun = env["run"]
    fake.existing = set()
    result = runner.invoke(app, ["deploy", "summarizer"])
    assert result.exit_code == 1
    assert "barubot-post(poster がまだない)" in result.stderr
