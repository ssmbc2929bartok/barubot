from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone

import httpx
import pytest

from barubot.generation.admin_cost import AdminCostReporter, jst_month_start
from tests.fakes.admin_cost import FakeCostReporter

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 30, 22, 20, tzinfo=JST)

Handler = Callable[[httpx.Request], httpx.Response]


def _reporter(handler: Handler) -> AdminCostReporter:
    return AdminCostReporter("admin-key", http=httpx.Client(transport=httpx.MockTransport(handler)))


def _row(cents: str) -> dict[str, object]:
    return {"cost": {"amount": cents, "currency": "USD", "list_amount": cents, "requests": 1}}


def test_month_to_date_in_jst_and_sums_pages() -> None:
    requests: list[httpx.Request] = []
    pages = [
        {"data": [_row("123.450000")], "has_more": True, "next_page": "p2"},
        {"data": [_row("76.550000"), _row("100.000000")], "has_more": False, "next_page": None},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=pages.pop(0))

    assert _reporter(handler).month_to_date_usd(NOW) == pytest.approx(3.0)

    first, second = requests
    assert first.url.path == "/v1/organizations/analytics/cost"
    # 日本時間の 12/1 0:00 は UTC の 11/30 15:00
    assert first.url.params["starting_at"] == "2026-11-30T15:00:00Z"
    assert first.url.params["ending_at"] == "2026-12-30T13:20:00Z"
    assert "page" not in first.url.params
    assert second.url.params["page"] == "p2"
    assert first.headers["x-api-key"] == "admin-key"
    assert first.headers["anthropic-beta"] == "analytics-usage-cost-2026-08-24"
    assert first.headers["anthropic-version"] == "2026-10-21"


def test_no_rows_is_zero() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [], "has_more": False, "next_page": None})

    assert _reporter(handler).month_to_date_usd(NOW) == 0.0


def test_first_hour_of_month_is_zero_without_calling() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("呼ばない")

    assert _reporter(handler).month_to_date_usd(datetime(2027, 1, 1, 0, 30, tzinfo=JST)) == 0.0


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(401, json={}),
        lambda r: httpx.Response(500, json={}),
        lambda r: httpx.Response(200, text="not json"),
        lambda r: httpx.Response(200, json={"unexpected": True}),
        lambda r: httpx.Response(200, json={"data": [_row("abc")], "has_more": False}),
    ],
)
def test_failures_return_none(handler: Handler) -> None:
    assert _reporter(handler).month_to_date_usd(NOW) is None


def test_network_error_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("時間切れ", request=request)

    assert _reporter(handler).month_to_date_usd(NOW) is None


def test_jst_month_start() -> None:
    assert jst_month_start(datetime(2026, 11, 30, 15, 0, tzinfo=UTC)) == datetime(
        2026, 12, 1, tzinfo=JST
    )


def test_fake_cost_reporter() -> None:
    fake = FakeCostReporter(values=[1.5, None])
    assert fake.month_to_date_usd(NOW) == 1.5
    assert fake.month_to_date_usd(NOW) is None


def test_filters_to_api_key_when_given() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": [_row("50.000000")], "has_more": False})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    reporter = AdminCostReporter("admin-key", api_key_id="apikey_01abc", http=http)
    assert reporter.month_to_date_usd(NOW) == pytest.approx(0.5)
    assert requests[0].url.params.get_list("api_key_ids[]") == ["apikey_01abc"]
    assert "api_key_ids%5B%5D=apikey_01abc" in str(requests[0].url)


def test_no_key_filter_by_default() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": [], "has_more": False})

    _reporter(handler).month_to_date_usd(NOW)
    assert "api_key_ids[]" not in requests[0].url.params
