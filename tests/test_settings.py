from pathlib import Path

import pytest

from barubot.storage.settings import load_settings

NAMES = [
    "X_CLIENT_ID",
    "X_CLIENT_SECRET",
    "X_BEARER_TOKEN",
    "X_BOT_USER_ID",
    "X_MAIN_USER_ID",
    "X_MAIN_USERNAME",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_ADMIN_API_KEY",
    "ANTHROPIC_API_KEY_ID",
    "VOYAGE_API_KEY",
    "GITHUB_TOKEN",
    "GITHUB_REPOSITORY",
    "GCP_PROJECT_ID",
    "GCP_REGION",
    "BARUBOT_BUCKET",
    "BARUBOT_TASKS_QUEUE",
    "BARUBOT_REPLIER_URL",
    "BARUBOT_INVOKER_SA",
    "BARUBOT_AUDIENCE",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


def test_defaults_without_env_file(tmp_path: Path) -> None:
    settings = load_settings(tmp_path)
    assert settings.gcp_region == "asia-northeast1"
    assert settings.barubot_tasks_queue == "barubot-reply"
    assert settings.anthropic_api_key is None


def test_reads_private_env_file(tmp_path: Path) -> None:
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / ".env").write_text(
        "ANTHROPIC_API_KEY=from-file\nGITHUB_REPOSITORY=owner/repo\n", encoding="utf-8"
    )
    settings = load_settings(tmp_path)
    assert settings.anthropic_api_key == "from-file"
    assert settings.github_repository == "owner/repo"


def test_environment_wins_over_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / ".env").write_text("VOYAGE_API_KEY=from-file\n", encoding="utf-8")
    monkeypatch.setenv("VOYAGE_API_KEY", "from-env")
    assert load_settings(tmp_path).voyage_api_key == "from-env"


def test_reads_audience(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BARUBOT_AUDIENCE", "https://summarizer.example")
    assert load_settings(tmp_path).barubot_audience == "https://summarizer.example"


def test_env_example_lists_every_name() -> None:
    example = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    keys = [line.split("=")[0] for line in example.splitlines() if "=" in line]
    assert keys == NAMES
