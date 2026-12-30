"""`config.toml` の読み込みと検証。"""

import tomllib
from pathlib import Path
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from barubot.storage.paths import repo_root

PositiveInt = Annotated[int, Field(gt=0)]
PositiveFloat = Annotated[float, Field(gt=0)]
Ratio = Annotated[float, Field(ge=0, le=1)]
TimeOfDay = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
NonEmptyStr = Annotated[str, Field(min_length=1)]


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PostConfig(_Section):
    schedule_jst: Annotated[list[TimeOfDay], Field(min_length=1)]


class SummaryConfig(_Section):
    initial_rate: Ratio
    rewrite_interval_months: PositiveInt


class CallConfig(_Section):
    interval_min: PositiveInt
    interval_max: PositiveInt
    mention: bool
    name: NonEmptyStr

    @model_validator(mode="after")
    def _check_interval(self) -> Self:
        if self.interval_min > self.interval_max:
            raise ValueError("interval_min は interval_max 以下にする")
        return self


class MaterialConfig(_Section):
    max_tokens: PositiveInt
    weight_answers: PositiveInt
    weight_past_posts: PositiveInt
    weight_blog: PositiveInt
    candidate_multiplier: PositiveInt
    past_post_half_life_months: PositiveFloat


class LatestPostsConfig(_Section):
    fetch_interval_minutes: PositiveInt
    max_count: PositiveInt


class BlogConfig(_Section):
    base_url: NonEmptyStr
    fetch_interval_hours: PositiveInt


class BudgetConfig(_Section):
    monthly_usd: PositiveFloat
    early_month_margin: Ratio


class ReplyLogConfig(_Section):
    retention_days: PositiveInt


class RetryConfig(_Section):
    max_retries: PositiveInt
    interval_seconds: PositiveInt


class RegenerateConfig(_Section):
    max_retries: PositiveInt


class InitConfig(_Section):
    batch_size: PositiveInt


class LearnConfig(_Section):
    batch_size: PositiveInt


class BadExampleCheckConfig(_Section):
    max_tokens: PositiveInt


class Config(_Section):
    post: PostConfig
    summary: SummaryConfig
    call: CallConfig
    material: MaterialConfig
    latest_posts: LatestPostsConfig
    blog: BlogConfig
    budget: BudgetConfig
    reply_log: ReplyLogConfig
    retry: RetryConfig
    regenerate: RegenerateConfig
    init: InitConfig
    learn: LearnConfig
    bad_example_check: BadExampleCheckConfig


def load_config(root: Path | None = None) -> Config:
    """`root` の `config.toml` を読んで検証する。"""
    base = repo_root() if root is None else root
    with (base / "config.toml").open("rb") as file:
        data = tomllib.load(file)
    return Config.model_validate(data)
