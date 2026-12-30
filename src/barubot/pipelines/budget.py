"""今月の使用額と予算のペース判定(FR-11)。poster の雑談投稿と `barubot status`(T10)が使う。"""

import calendar
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from barubot.generation.admin_cost import CostReporter
from barubot.storage.config import BudgetConfig
from barubot.storage.firestore_models import XUsage

JST = ZoneInfo("Asia/Tokyo")

# X の単価(ドル。設計書 7. の料金の前提、2026-12-12 に確認)。URL つきの投稿はしないので数えない
X_UNIT_PRICES_USD = {
    "posts": 0.015,
    "replies": 0.010,
    "notifications": 0.005,  # X Activity API の通知は1件ごとにポストの読み取りとして課金(v1.1)
    "reads": 0.005,
}


class UsageStore(Protocol):
    def list_x_usage(self, start_date: str, end_date: str) -> dict[str, XUsage]: ...


@dataclass(frozen=True)
class MonthlyCost:
    x_usd: float
    claude_usd: float | None  # Admin API から取れなかったら None

    @property
    def total_usd(self) -> float | None:
        return None if self.claude_usd is None else self.x_usd + self.claude_usd


def x_cost_usd(usage: XUsage) -> float:
    return sum(getattr(usage, kind) * price for kind, price in X_UNIT_PRICES_USD.items())


def month_to_date_cost(store: UsageStore, reporter: CostReporter, now: datetime) -> MonthlyCost:
    """日本時間の今月1日から今日までの使用額。"""
    local = now.astimezone(JST)
    start = local.replace(day=1).strftime("%Y-%m-%d")
    usages = store.list_x_usage(start, local.strftime("%Y-%m-%d"))
    x_usd = sum(x_cost_usd(usage) for usage in usages.values())
    return MonthlyCost(x_usd=x_usd, claude_usd=reporter.month_to_date_usd(now))


def pace_limit_usd(config: BudgetConfig, now: datetime) -> float:
    """基準額 = 予算 * 今日までの日数 / その月の日数 + 予算 * 月初の余裕(日本時間。上限なし)。"""
    local = now.astimezone(JST)
    days = calendar.monthrange(local.year, local.month)[1]
    return config.monthly_usd * local.day / days + config.monthly_usd * config.early_month_margin


def over_pace(cost: MonthlyCost, config: BudgetConfig, now: datetime) -> bool:
    """基準額を超えていたら真(ちょうどは超えていない)。Claude の額が取れなければ判定しない。"""
    total = cost.total_usd
    return total is not None and total > pace_limit_usd(config, now)
