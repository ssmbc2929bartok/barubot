"""X の Webhook の登録と X Activity API の購読(`barubot x-webhook`。設計書 v1.1)。

Webhook の登録・一覧は App-only の Bearer トークン、購読はばるぼっとのユーザートークン
(メンション・リプライは非公開のイベントで、認可したユーザーの分しか作れない)。
"""

from dataclasses import dataclass
from typing import Any

import httpx

from barubot.x_client.client import API_BASE
from barubot.x_client.errors import XApiError

# 購読する2種類(設計書 v1.1)
EVENT_TYPES = frozenset({"post.mention.create", "post.reply.create"})


@dataclass(frozen=True)
class Webhook:
    id: str
    url: str
    valid: bool


@dataclass(frozen=True)
class Subscription:
    id: str
    event_type: str
    user_id: str | None
    webhook_id: str | None


class XWebhookAdmin:
    def __init__(self, http: httpx.Client | None = None) -> None:
        self._http = http or httpx.Client(timeout=30)

    def _call(
        self, method: str, path: str, token: str, *, params: dict[str, str] | None = None,
        json: object = None,
    ) -> dict[str, Any]:  # fmt: skip
        try:
            response = self._http.request(
                method, API_BASE + path, params=params, json=json,
                headers={"Authorization": f"Bearer {token}"},
            )  # fmt: skip
        except httpx.HTTPError as error:
            raise XApiError(f"X API を呼べなかった: {error}") from error
        if response.is_error:
            raise XApiError(
                f"X API が {response.status_code} を返した: {response.text}", response.status_code
            )
        body = response.json()
        if not isinstance(body, dict):
            raise XApiError("X API の応答の形が違う")
        return body

    def list_webhooks(self, bearer: str) -> list[Webhook]:
        body = self._call("GET", "/webhooks", bearer)
        return [
            Webhook(str(w["id"]), str(w["url"]), bool(w.get("valid")))
            for w in body.get("data") or []
        ]

    def create_webhook(self, bearer: str, url: str) -> Webhook:
        data = self._call("POST", "/webhooks", bearer, json={"url": url})["data"]
        return Webhook(str(data["id"]), str(data["url"]), bool(data.get("valid")))

    def list_subscriptions(self, user_token: str, user_id: str) -> list[Subscription]:
        items: list[Subscription] = []
        params = {"user_id": user_id}
        while True:
            body = self._call("GET", "/activity/subscriptions", user_token, params=params)
            for item in body.get("data") or []:
                items.append(
                    Subscription(
                        id=str(item.get("subscription_id")),
                        event_type=str(item.get("event_type")),
                        user_id=(item.get("filter") or {}).get("user_id"),
                        webhook_id=item.get("webhook_id"),
                    )
                )
            token = (body.get("meta") or {}).get("next_token")
            if not token:
                return items
            params = {**params, "pagination_token": str(token)}

    def create_subscription(
        self, user_token: str, event_type: str, user_id: str, webhook_id: str
    ) -> str:
        payload = {
            "event_type": event_type,
            "filter": {"user_id": user_id},
            "webhook_id": webhook_id,
        }
        body = self._call("POST", "/activity/subscriptions", user_token, json=payload)
        return str(body["data"]["subscription"]["subscription_id"])
