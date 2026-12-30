"""`barubot deploy [サービス名]`:前の確かめ、回答集の埋め込みの同期、ビルドとデプロイ、定時ジョブ。

gcloud と git は子プロセスで呼ぶ(`run` をテストで差し替える)。
ビルドは Cloud Build で行うので、手元に Docker は要らない。
"""

import subprocess
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from barubot.commands import parts
from barubot.commands.importing import GOOGLE_ERRORS, LineProgress
from barubot.commands.init import fail
from barubot.pipelines.answer_sync import sync_answer_embeddings
from barubot.retrieval.embedder import EmbeddingError
from barubot.storage.check_results import latest_check_summary
from barubot.storage.config import Config, load_config
from barubot.storage.data_files import answers_ready, load_answers
from barubot.storage.paths import repo_root
from barubot.storage.settings import Settings, load_settings

SCHEDULER_TIME_ZONE = "Asia/Tokyo"
SCHEDULER_RETRIES = 5
RETRY_SECONDS = 60
RUNTIME_ACCOUNT = "barubot-runtime"
REPOSITORY = "barubot"  # Artifact Registry のリポジトリ名


@dataclass(frozen=True)
class Service:
    name: str
    timeout_seconds: int
    public: bool  # 誰でも呼べる(receiver だけ)
    secrets: tuple[str, ...]  # Secret Manager から入れる環境変数(秘密の名前も同じ)
    env: tuple[str, ...]  # 手元の設定から値を渡す環境変数

    @property
    def cloud_run_name(self) -> str:
        return f"barubot-{self.name}"

    @property
    def dockerfile(self) -> str:
        return f"Dockerfile.{self.name}"


_COMMON_ENV = ("GCP_PROJECT_ID", "GCP_REGION")
# 上げる順番:receiver は replier の URL を、定時ジョブは poster・summarizer の URL を使う
SERVICES: dict[str, Service] = {
    "replier": Service(
        "replier", 300, False,
        ("X_CLIENT_ID", "X_CLIENT_SECRET", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY", "GITHUB_TOKEN"),
        (*_COMMON_ENV, "BARUBOT_BUCKET", "BARUBOT_INVOKER_SA", "X_BOT_USER_ID", "X_MAIN_USER_ID",
         "GITHUB_REPOSITORY"),
    ),
    "poster": Service(
        "poster", 300, False,
        ("X_CLIENT_ID", "X_CLIENT_SECRET", "ANTHROPIC_API_KEY", "ANTHROPIC_ADMIN_API_KEY",
         "VOYAGE_API_KEY", "GITHUB_TOKEN"),
        (*_COMMON_ENV, "BARUBOT_BUCKET", "BARUBOT_INVOKER_SA", "X_BOT_USER_ID", "X_MAIN_USER_ID",
         "X_MAIN_USERNAME", "GITHUB_REPOSITORY", "ANTHROPIC_API_KEY_ID"),
    ),
    "summarizer": Service(
        "summarizer", 900, False,
        ("ANTHROPIC_API_KEY",),
        (*_COMMON_ENV, "BARUBOT_BUCKET", "BARUBOT_INVOKER_SA"),
    ),
    "receiver": Service(
        "receiver", 300, True,
        ("X_CLIENT_SECRET",),
        (*_COMMON_ENV, "BARUBOT_TASKS_QUEUE", "BARUBOT_REPLIER_URL", "BARUBOT_INVOKER_SA",
         "X_BOT_USER_ID"),
    ),
}  # fmt: skip


class DeployConfigError(ValueError):
    """config.toml の値を Cloud Scheduler の式に直せない。"""


@dataclass(frozen=True)
class SchedulerJob:
    name: str
    cron: str
    service: str  # 呼ぶサービス
    path: str


# --- Cloud Scheduler の式 ---


def post_jobs(times: Sequence[str]) -> list[SchedulerJob]:
    """分が同じ時刻は1つの式にまとめる。分が違えば分ごとにジョブを分ける。"""
    by_minute: dict[int, list[int]] = defaultdict(list)
    for value in times:
        hour, minute = (int(part) for part in value.split(":"))
        if not (0 <= hour < 24 and 0 <= minute < 60):
            raise DeployConfigError(f"post.schedule_jst の時刻が正しくない: {value}")
        by_minute[minute].append(hour)
    if not by_minute:
        raise DeployConfigError("post.schedule_jst が空")

    def cron(minute: int) -> str:
        return f"{minute} {','.join(str(h) for h in sorted(set(by_minute[minute])))} * * *"

    if len(by_minute) == 1:
        [minute] = by_minute
        return [SchedulerJob("barubot-post", cron(minute), "poster", "/jobs/post")]
    return [
        SchedulerJob(f"barubot-post-m{minute:02d}", cron(minute), "poster", "/jobs/post")
        for minute in sorted(by_minute)
    ]


def fetch_posts_cron(minutes: int) -> str:
    if 0 < minutes < 60 and 60 % minutes == 0:
        return f"*/{minutes} * * * *"
    if minutes >= 60 and minutes % 60 == 0 and 24 % (minutes // 60) == 0:
        return f"5 */{minutes // 60} * * *"
    raise DeployConfigError(f"latest_posts.fetch_interval_minutes を式に直せない: {minutes}")


def fetch_blog_cron(hours: int) -> str:
    if hours == 24:
        return "0 4 * * *"
    if 0 < hours < 24 and 24 % hours == 0:
        return f"0 */{hours} * * *"
    raise DeployConfigError(f"blog.fetch_interval_hours を式に直せない: {hours}")


def summary_cron(months: int) -> str:
    if 0 < months <= 12 and 12 % months == 0:
        return f"0 5 1 */{months} *"
    raise DeployConfigError(f"summary.rewrite_interval_months を式に直せない: {months}")


def scheduler_jobs(config: Config) -> list[SchedulerJob]:
    return [
        *post_jobs(config.post.schedule_jst),
        SchedulerJob(
            "barubot-fetch-posts",
            fetch_posts_cron(config.latest_posts.fetch_interval_minutes),
            "poster",
            "/jobs/fetch-posts",
        ),
        SchedulerJob(
            "barubot-fetch-blog",
            fetch_blog_cron(config.blog.fetch_interval_hours),
            "poster",
            "/jobs/fetch-blog",
        ),
        SchedulerJob(
            "barubot-summary",
            summary_cron(config.summary.rewrite_interval_months),
            "summarizer",
            "/jobs/summary",
        ),
    ]


# --- 子プロセス ---


def run(args: Sequence[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """子プロセスを呼ぶ(テストで差し替える)。失敗しても例外にしない。"""
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, check=False)


class CommandError(Exception):
    pass


def _ok(args: Sequence[str], cwd: Path | None = None) -> str:
    result = run(args, cwd)
    if result.returncode != 0:
        raise CommandError(f"{' '.join(args[:3])} … が失敗した: {result.stderr.strip()}")
    return result.stdout.strip()


# --- 前の確かめ ---


def prechecks(root: Path) -> list[str]:
    """デプロイを止める理由の一覧(空なら進めてよい)。"""
    problems: list[str] = []
    if run(["git", "fetch", "origin", "main"], root).returncode != 0:
        problems.append("git fetch に失敗した(main と比べられない)")
    elif run(["git", "merge-base", "--is-ancestor", "origin/main", "HEAD"], root).returncode != 0:
        problems.append("手元が main より古い。git pull で本番の自動コミットを取り込んでから打つ")
    status = run(["git", "status", "--porcelain", "--untracked-files=no"], root)
    if status.returncode != 0 or status.stdout.strip():
        problems.append("コミットしていない変更がある(本番と公開リポジトリの中身がずれる)")
    if not answers_ready(root):
        problems.append("回答集が300件に足りない(barubot init)")
    latest = latest_check_summary(parts.make_bucket())
    if latest is None or not latest.passed:
        problems.append(
            "いちばん新しいローカル検査が合格でない、または検査をしていない(barubot check)"
        )
    return problems


# --- ビルドとデプロイ ---


def _image(settings: Settings, project: str, service: Service, commit: str) -> str:
    return f"{settings.gcp_region}-docker.pkg.dev/{project}/{REPOSITORY}/{service.name}:{commit}"


def _service_url(service: Service, project: str, region: str) -> str | None:
    result = run(
        ["gcloud", "run", "services", "describe", service.cloud_run_name, "--project", project,
         "--region", region, "--format", "value(status.url)"]
    )  # fmt: skip
    url = result.stdout.strip()
    return url if result.returncode == 0 and url else None


def _env_value(settings: Settings, name: str, urls: dict[str, str | None]) -> str | None:
    if name == "BARUBOT_REPLIER_URL":
        return urls.get("replier") or settings.barubot_replier_url
    value = getattr(settings, name.lower())
    return None if value is None else str(value)


def deploy_service(
    service: Service, settings: Settings, project: str, commit: str, root: Path,
    urls: dict[str, str | None],
) -> str:  # fmt: skip
    """1つのサービスをビルドして上げ、URL を返す。"""
    region = settings.gcp_region
    image = _image(settings, project, service, commit)
    config = (
        "steps:\n- name: gcr.io/cloud-builders/docker\n"
        f"  args: [build, -f, {service.dockerfile}, -t, {image}, .]\nimages: [{image}]\n"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as file:
        file.write(config)
    _ok(["gcloud", "builds", "submit", "--project", project, "--region", region,
         "--config", file.name, str(root)])  # fmt: skip

    env = {name: _env_value(settings, name, urls) for name in service.env}
    missing = [name for name, value in env.items() if not value]
    if missing:
        raise CommandError(f"private/.env に {', '.join(missing)} がない")
    url_before = urls.get(service.name)
    if url_before is not None and not service.public:
        env["BARUBOT_AUDIENCE"] = url_before  # OIDC の audience はサービス自身の URL
    args = [
        "gcloud", "run", "deploy", service.cloud_run_name, "--project", project,
        "--region", region, "--image", image,
        "--service-account", f"{RUNTIME_ACCOUNT}@{project}.iam.gserviceaccount.com",
        "--min-instances", "0", "--memory", "512Mi", "--cpu", "1",
        "--timeout", str(service.timeout_seconds), "--concurrency", "80",
        "--set-env-vars", ",".join(f"{k}={v}" for k, v in env.items()),
        "--set-secrets", ",".join(f"{name}={name}:latest" for name in service.secrets),
        "--allow-unauthenticated" if service.public else "--no-allow-unauthenticated",
    ]  # fmt: skip
    _ok(args)
    url = _service_url(service, project, region)
    if url is None:
        raise CommandError(f"{service.cloud_run_name} の URL を読めなかった")
    if not service.public:
        if url_before is None:  # 初めて上げたときは、URL が分かってから audience を入れる
            audience = f"BARUBOT_AUDIENCE={url}"
            _ok(["gcloud", "run", "services", "update", service.cloud_run_name, "--project",
                 project, "--region", region, "--update-env-vars", audience])  # fmt: skip
        _ok(["gcloud", "run", "services", "add-iam-policy-binding", service.cloud_run_name,
             "--project", project, "--region", region,
             "--member", f"serviceAccount:{settings.barubot_invoker_sa}",
             "--role", "roles/run.invoker"])  # fmt: skip
    return url


def update_scheduler(
    jobs: Sequence[SchedulerJob], settings: Settings, project: str, urls: dict[str, str | None]
) -> list[str]:
    """定時ジョブを作るか更新する。作れなかったジョブの名前を返す。"""
    failed: list[str] = []
    region = settings.gcp_region
    for job in jobs:
        base = urls.get(job.service)
        if base is None:
            failed.append(f"{job.name}({job.service} がまだない)")
            continue
        exists = run(["gcloud", "scheduler", "jobs", "describe", job.name, "--project", project,
                      "--location", region]).returncode == 0  # fmt: skip
        args = [
            "gcloud", "scheduler", "jobs", "update" if exists else "create", "http", job.name,
            "--project", project, "--location", region, "--schedule", job.cron,
            "--time-zone", SCHEDULER_TIME_ZONE, "--uri", base + job.path, "--http-method", "POST",
            "--oidc-service-account-email", str(settings.barubot_invoker_sa),
            "--oidc-token-audience", base,
            "--max-retry-attempts", str(SCHEDULER_RETRIES),
            "--min-backoff", f"{RETRY_SECONDS}s", "--max-backoff", f"{RETRY_SECONDS}s",
            "--max-doublings", "0",
        ]  # fmt: skip
        try:
            _ok(args)
        except CommandError as error:
            typer.echo(f"  定時ジョブ {job.name} を設定できませんでした: {error}", err=True)
            failed.append(job.name)
    return failed


def deploy(
    service: Annotated[
        str | None, typer.Argument(help="1つだけ上げるときのサービス名(receiver など)")
    ] = None,
) -> None:
    """本番へデプロイする(既定で4つ)。定時ジョブを config.toml に合わせる。"""
    if service is not None and service not in SERVICES:
        fail(f"サービス名は {', '.join(SERVICES)} のどれかです", ValueError(service))
    root = repo_root()
    settings = load_settings()
    try:
        jobs = scheduler_jobs(load_config())
    except DeployConfigError as error:
        fail("config.toml の間隔を Cloud Scheduler の式に直せないので、デプロイしません", error)
    try:
        problems = prechecks(root)
    except (parts.MissingSettingError, *GOOGLE_ERRORS) as error:
        fail("デプロイの前の確かめができませんでした", error)
    if problems:
        typer.echo("デプロイしません:", err=True)
        for problem in problems:
            typer.echo(f"  - {problem}", err=True)
        raise typer.Exit(1)
    if not settings.gcp_project_id or not settings.barubot_invoker_sa:
        fail("デプロイの準備ができませんでした", parts.MissingSettingError(
            "private/.env に GCP_PROJECT_ID か BARUBOT_INVOKER_SA がない"))  # fmt: skip
    project = settings.gcp_project_id

    try:
        sync_answer_embeddings(
            load_answers(root), parts.make_embedder(), parts.make_firestore_store(),
            LineProgress("回答集の埋め込み"),
        )  # fmt: skip
    except (EmbeddingError, parts.MissingSettingError, *GOOGLE_ERRORS) as error:
        fail("回答集の埋め込みを同期できなかったので、デプロイしません", error)

    commit = _ok(["git", "rev-parse", "--short", "HEAD"], root)
    targets = [SERVICES[service]] if service else list(SERVICES.values())
    urls = {s.name: _service_url(s, project, settings.gcp_region) for s in SERVICES.values()}
    failed: list[str] = []
    for target in targets:
        typer.echo(f"{target.cloud_run_name} を上げています…")
        try:
            urls[target.name] = deploy_service(target, settings, project, commit, root, urls)
        except CommandError as error:
            typer.echo(f"  {target.cloud_run_name} のデプロイに失敗しました: {error}", err=True)
            failed.append(target.cloud_run_name)
            continue
        typer.echo(f"  {target.cloud_run_name} を上げました:{urls[target.name]}")

    if len({job.name for job in jobs if job.name.startswith("barubot-post")}) > 1:
        typer.echo("雑談投稿の時刻の分が違うので、雑談投稿の定時ジョブを分ごとに分けて作ります")
    failed += update_scheduler(jobs, settings, project, urls)
    if failed:
        typer.echo(f"失敗したもの:{', '.join(failed)}", err=True)
        raise typer.Exit(1)
    typer.echo("デプロイが終わりました")
