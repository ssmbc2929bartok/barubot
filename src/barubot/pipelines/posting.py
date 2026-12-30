"""本番の雑談投稿(poster の `/jobs/post` の中身。FR-01、FR-11、CR-04、CR-09)。"""

import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from barubot.generation.admin_cost import CostReporter
from barubot.pipelines.budget import UsageStore, month_to_date_cost, over_pace
from barubot.pipelines.generation_data import Summary
from barubot.pipelines.generation_flows import GenerationDeps, create_post, decide_attach_summary
from barubot.pipelines.x_flags import FlagStore, call_x, clear_credit_flag
from barubot.storage.config import Config
from barubot.storage.data_files import answers_ready
from barubot.storage.firestore_models import XUsageKind
from barubot.storage.summary_store import summary_rate
from barubot.x_client.client import XClient

logger = logging.getLogger(__name__)

PostOutcome = Literal[
    "stopped",  # 停止中
    "initNotDone",  # init の300件がそろっていない
    "alreadyPosted",  # 投稿直前の印が同じ(やり直し)
    "overBudget",  # ペース判定で休んだ
    "skipped",  # 作り直しを使い切った(投稿しない)
    "posted",
]


class PostStore(FlagStore, UsageStore, Protocol):
    def increment_x_usage(self, kind: XUsageKind, now: datetime, count: int = 1) -> None: ...


@dataclass(frozen=True)
class PosterDeps:
    store: PostStore
    x: XClient
    cost: CostReporter
    generation: Callable[[], GenerationDeps]
    summary: Callable[[], Summary | None]
    config: Config
    main_username: str  # @なし
    now: Callable[[], datetime]
    rng: random.Random
    root: Path | None = None  # data/answers.json の置き場所(テスト用)


def _next_call(deps: PosterDeps, post_count: int) -> int:
    call = deps.config.call
    return post_count + deps.rng.randint(call.interval_min, call.interval_max)


def run_post(deps: PosterDeps, schedule_time: str) -> PostOutcome:
    """雑談投稿を1回。`schedule_time` は Cloud Scheduler の予定時刻(手で呼んだら呼ばれた時刻)。"""
    store = deps.store
    runtime = store.get_runtime()
    if runtime.stopped:
        logger.info("停止中なので雑談投稿をしない")
        return "stopped"
    if not answers_ready(deps.root):
        logger.info("init の回答集がそろっていないので雑談投稿をしない")
        return "initNotDone"
    if runtime.last_post_schedule_time == schedule_time:
        logger.warning("投稿直前の印があるやり直しなので投稿しない: %s", schedule_time)
        return "alreadyPosted"
    cost = month_to_date_cost(store, deps.cost, deps.now())
    if cost.claude_usd is None:
        logger.warning("Claude の使用額を取れなかったので、予算の判定をせずに投稿する")
    if over_pace(cost, deps.config.budget, deps.now()):
        logger.info("予算のペースを超えているので休む(今月 %.2f ドル)", cost.total_usd or 0)
        return "overBudget"

    post_count = runtime.post_count or 0
    next_call_at = runtime.next_call_at
    if next_call_at is None:
        next_call_at = _next_call(deps, post_count)
        store.update_runtime(next_call_at=next_call_at)
    is_call = post_count + 1 >= next_call_at  # 呼ぶ回に達したら(投稿できなければ持ち越し)
    attach = False
    if not is_call:
        rate = summary_rate(runtime, deps.config.summary.initial_rate)
        attach = decide_attach_summary(rate, deps.rng)
    prefix = f"@{deps.main_username} " if is_call and deps.config.call.mention else ""
    result = create_post(
        deps.generation(),
        call=is_call,
        attach_summary=attach,
        summary=deps.summary() if attach else None,
        prefix=prefix,
    )
    if result.text is None:
        logger.warning("作り直しを使い切ったので、この回は投稿しない: %s", result.failure_reasons)
        return "skipped"

    store.update_runtime(last_post_schedule_time=schedule_time)
    call_x(store, lambda: deps.x.create_post(result.text or ""))
    store.increment_x_usage("posts", deps.now())
    clear_credit_flag(store)
    fields: dict[str, object] = {"post_count": post_count + 1}
    if is_call:
        fields["next_call_at"] = _next_call(deps, post_count + 1)
    store.update_runtime(**fields)
    logger.info("雑談投稿をした(%s回目%s)", post_count + 1, "、呼ぶ回" if is_call else "")
    return "posted"
