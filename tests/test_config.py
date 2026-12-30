import tomllib
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from barubot.storage.config import Config, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]


def _repo_data() -> dict[str, Any]:
    with (REPO_ROOT / "config.toml").open("rb") as file:
        return tomllib.load(file)


def test_repo_config() -> None:
    assert load_config(REPO_ROOT).model_dump() == {
        "post": {"schedule_jst": ["12:30", "21:30"]},
        "summary": {"initial_rate": 0.3, "rewrite_interval_months": 1},
        "call": {"interval_min": 25, "interval_max": 35, "mention": False, "name": "ばる〜"},
        "material": {
            "max_tokens": 50000,
            "weight_answers": 2,
            "weight_past_posts": 2,
            "weight_blog": 1,
            "candidate_multiplier": 2,
            "past_post_half_life_months": 2.5,
        },
        "latest_posts": {"fetch_interval_minutes": 60, "max_count": 25},
        "blog": {"base_url": "[ブログのURL]", "fetch_interval_hours": 24},
        "budget": {"monthly_usd": 20, "early_month_margin": 0.2},
        "reply_log": {"retention_days": 90},
        "retry": {"max_retries": 5, "interval_seconds": 60},
        "regenerate": {"max_retries": 5},
        "init": {"batch_size": 10},
        "learn": {"batch_size": 100},
        "bad_example_check": {"max_tokens": 50000},
    }


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("post", "schedule_jst", ["25:00"]),
        ("post", "schedule_jst", []),
        ("post", "unknown", 1),
        ("call", "interval_min", 36),
        ("summary", "initial_rate", 1.5),
        ("call", "name", ""),
    ],
)
def test_invalid_config(section: str, key: str, value: object) -> None:
    data = _repo_data()
    data[section][key] = value

    with pytest.raises(ValidationError):
        Config.model_validate(data)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path)


def test_root_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BARUBOT_ROOT", str(tmp_path))

    with pytest.raises(FileNotFoundError):
        load_config()
