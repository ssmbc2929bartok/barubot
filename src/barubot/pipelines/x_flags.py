"""X の呼び出しで、認証切れ・クレジット切れの印をつける(設計書 6.。replier と poster で共通)。"""

import logging
from collections.abc import Callable
from typing import Protocol

from barubot.storage.firestore_models import RuntimeSettings
from barubot.x_client.errors import XAuthExpiredError, XCreditDepletedError

logger = logging.getLogger(__name__)


class FlagStore(Protocol):
    def get_runtime(self) -> RuntimeSettings: ...

    def update_runtime(self, **fields: object) -> None: ...


def call_x[T](store: FlagStore, call: Callable[[], T]) -> T:
    """`call` を呼ぶ。認証切れ・クレジット切れなら印をつけて警告を出し、例外をそのまま上げる。"""
    try:
        return call()
    except XAuthExpiredError:
        store.update_runtime(x_auth_expired=True)
        logger.warning("X の認証が切れている。barubot x-login で認可し直す")
        raise
    except XCreditDepletedError:
        store.update_runtime(x_credit_depleted=True)
        logger.warning("X のクレジットが尽きている")
        raise


def clear_credit_flag(store: FlagStore) -> None:
    """投稿・返信が通ったら、クレジット切れの印を消す。"""
    if store.get_runtime().x_credit_depleted:
        store.update_runtime(x_credit_depleted=False)
