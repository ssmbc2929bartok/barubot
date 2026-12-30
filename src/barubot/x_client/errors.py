"""X API の失敗の振り分け(設計書 6.)。判定はステータスコードだけで、エラーの文面では判定しない。"""

CREDITS_DEPLETED_TYPE = "https://api.x.com/2/problems/credits-depleted"
PERMANENT_STATUSES = frozenset({400, 403, 404})


class XApiError(Exception):
    """X API の失敗の親。"""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class XPermanentError(XApiError):
    """やり直しても通らない(400・403・404)。返信ならすぐ諦める。"""


class XTransientError(XApiError):
    """ふつうの失敗(401・429・5xx、通信の失敗など)。やり直しに乗せる。"""


class XCreditDepletedError(XTransientError):
    """クレジット不足(402、type が credits-depleted)。印をつけたうえで、ふつうの失敗として扱う。"""


class XAuthExpiredError(XTransientError):
    """リフレッシュトークンが通らない、または `barubot x-login` をまだ打っていない。

    印(`xAuthExpired`)をつけたうえで、ふつうの失敗として扱う。
    """
