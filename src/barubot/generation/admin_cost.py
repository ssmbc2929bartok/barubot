"""Claude の今月の使用額(Admin API の Usage and Cost Analytics API)。

設計書の前提の `cost_report` は旧版(legacy)になっていたため、後継の
`GET /v1/organizations/analytics/cost`(ベータ)を使う。
"""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx

JST = ZoneInfo("Asia/Tokyo")
COST_URL = "https://api.anthropic.com/v1/organizations/analytics/cost"
HEADERS = {
    "anthropic-version": "2026-10-21",
    "anthropic-beta": "analytics-usage-cost-2026-08-24",
}

logger = logging.getLogger(__name__)


class CostReporter(Protocol):
    def month_to_date_usd(self, now: datetime) -> float | None:
        """今月(日本時間の月初から `now` まで)の使用額(ドル)。取れなかったら None。"""
        ...


def jst_month_start(now: datetime) -> datetime:
    local = now.astimezone(JST)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class AdminCostReporter:
    def __init__(
        self, admin_api_key: str, api_key_id: str | None = None, http: httpx.Client | None = None
    ) -> None:
        """`api_key_id`(`apikey_` で始まる ID)を渡すと、その API キーの分だけに絞る。"""
        self._http = http or httpx.Client(timeout=30)
        self._headers = {**HEADERS, "x-api-key": admin_api_key}
        self._api_key_id = api_key_id

    def month_to_date_usd(self, now: datetime) -> float | None:
        start = jst_month_start(now)
        # 期間は時間単位に切り捨てられる。月初の1時間目は範囲が空になるので 0 とする
        if now - start < timedelta(hours=1):
            return 0.0
        params: dict[str, str] = {"starting_at": _rfc3339(start), "ending_at": _rfc3339(now)}
        if self._api_key_id is not None:
            # ばるぼっとの API キーの分だけ(同じ組織のほかのアプリの分を数えない)
            params["api_key_ids[]"] = self._api_key_id
        total_cents = Decimal(0)
        try:
            while True:
                response = self._http.get(COST_URL, params=params, headers=self._headers)
                response.raise_for_status()
                body = response.json()
                for row in body["data"]:
                    total_cents += Decimal(row["cost"]["amount"])
                if not body.get("has_more"):
                    break
                params = {**params, "page": body["next_page"]}
        except (httpx.HTTPError, ValueError, KeyError, TypeError, ArithmeticError) as error:
            logger.warning("Claude の使用額を取れなかった: %s", error)
            return None
        return float(total_cents / 100)
