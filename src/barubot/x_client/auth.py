"""X の OAuth 2.0 のユーザートークンの更新(設計書 v1.1)。

アクセストークンは2時間で切れ、リフレッシュトークンは使い捨て。使う直前に期限を確かめ、
更新の印を取れた1か所だけが更新する。トークンの置き場所(Firestore)は呼び出し側が渡す。
"""

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol

import httpx

from barubot.x_client.errors import XAuthExpiredError, XTransientError

TOKEN_URL = "https://api.x.com/2/oauth2/token"
REFRESH_MARGIN = timedelta(minutes=5)  # 期限まで5分を切ったら更新する
LOCK_LEASE = timedelta(seconds=30)  # 更新の印の期限
WAIT_INTERVAL_SECONDS = 1.0
WAIT_LIMIT = timedelta(seconds=30)


class StoredTokens(Protocol):
    @property
    def access_token(self) -> str: ...

    @property
    def refresh_token(self) -> str: ...

    @property
    def expires_at(self) -> datetime: ...


class TokenStore(Protocol):
    """トークンの置き場所。`storage` の Firestore の部品が満たす。"""

    def load_x_tokens(self) -> StoredTokens | None:
        """なければ None(`barubot x-login` をまだ打っていない)。"""
        ...

    def try_lock_x_token_refresh(self, now: datetime, until: datetime) -> bool:
        """印がないか期限切れのときだけ、印を `until` まで取って真を返す(トランザクション)。"""
        ...

    def save_x_tokens(
        self, access_token: str, refresh_token: str, expires_at: datetime, now: datetime
    ) -> None:
        """新しいトークンを書き、印を外す。"""
        ...

    def release_x_token_lock(self) -> None:
        """更新に失敗したときに印を外す。"""
        ...


class AccessTokenProvider(Protocol):
    def access_token(self) -> str:
        """使えるアクセストークン。認証切れは XAuthExpiredError、そのほかは XTransientError。"""
        ...


class XTokenRefresher:
    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        store: TokenStore,
        http: httpx.Client | None = None,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._auth = (client_id, client_secret)
        self._store = store
        self._http = http or httpx.Client(timeout=30)
        self._clock = clock
        self._sleep = sleep

    def access_token(self) -> str:
        started = self._clock()
        while True:
            now = self._clock()
            tokens = self._store.load_x_tokens()
            if tokens is None:
                raise XAuthExpiredError("X のトークンがない(barubot x-login をまだ打っていない)")
            if tokens.expires_at - now > REFRESH_MARGIN:
                return tokens.access_token
            if self._store.try_lock_x_token_refresh(now, now + LOCK_LEASE):
                return self._refresh(tokens.refresh_token)
            # ほかの所が更新中。少し待って読み直す
            if now - started >= WAIT_LIMIT:
                raise XTransientError("X のトークンの更新を待ちきれなかった")
            self._sleep(WAIT_INTERVAL_SECONDS)

    def _refresh(self, refresh_token: str) -> str:
        try:
            response = self._http.post(
                TOKEN_URL,
                auth=self._auth,
                data={"grant_type": "refresh_token", "refresh_token": refresh_token},
            )
        except httpx.HTTPError as error:
            self._store.release_x_token_lock()
            raise XTransientError(f"X のトークンの更新に失敗した: {error}") from error

        if response.status_code in (400, 401):
            # invalid_grant(期限切れ・取り消し)や、クライアントの認証の失敗。x-login で直す
            self._store.release_x_token_lock()
            raise XAuthExpiredError(
                f"X のトークンの更新が {response.status_code} で通らない", response.status_code
            )
        if response.is_error:
            self._store.release_x_token_lock()
            raise XTransientError(
                f"X のトークンの更新が {response.status_code} で失敗した", response.status_code
            )
        try:
            body = response.json()
            access_token = str(body["access_token"])
            new_refresh_token = str(body["refresh_token"])
            expires_in = int(body["expires_in"])
        except (ValueError, KeyError, TypeError) as error:
            self._store.release_x_token_lock()
            raise XTransientError(f"X のトークンの応答の形が違う: {error}") from error

        now = self._clock()
        self._store.save_x_tokens(
            access_token, new_refresh_token, now + timedelta(seconds=expires_in), now
        )
        return access_token
