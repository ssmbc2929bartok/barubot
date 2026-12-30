"""X のトークンの置き場所(Firestore の xAuth/bot)。エミュレータで確かめる。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from google.cloud import firestore

from barubot.storage.firestore_store import FirestoreStore

pytestmark = pytest.mark.emulator

NOW = datetime(2026, 12, 30, 13, 0, tzinfo=UTC)


@pytest.fixture
def store(firestore_client: firestore.Client) -> FirestoreStore:
    return FirestoreStore(firestore_client, reply_log_retention_days=90)


def test_save_and_load(store: FirestoreStore, firestore_client: firestore.Client) -> None:
    assert store.load_x_tokens() is None
    store.save_x_tokens("acc", "ref", NOW + timedelta(hours=2), NOW)

    raw = firestore_client.collection("xAuth").document("bot").get().to_dict() or {}
    assert set(raw) == {"accessToken", "refreshToken", "expiresAt", "refreshLockUntil", "updatedAt"}
    tokens = store.load_x_tokens()
    assert tokens is not None
    assert (tokens.access_token, tokens.refresh_token) == ("acc", "ref")
    assert tokens.expires_at == NOW + timedelta(hours=2)
    assert tokens.refresh_lock_until is None


def test_lock_without_tokens_is_refused(store: FirestoreStore) -> None:
    assert store.try_lock_x_token_refresh(NOW, NOW + timedelta(seconds=30)) is False


def test_only_one_of_many_gets_the_lock(store: FirestoreStore) -> None:
    store.save_x_tokens("acc", "ref", NOW, NOW)
    until = NOW + timedelta(seconds=30)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.try_lock_x_token_refresh(NOW, until), range(8)))
    assert results.count(True) == 1


def test_lock_expires_and_save_or_release_clears_it(store: FirestoreStore) -> None:
    store.save_x_tokens("acc", "ref", NOW, NOW)
    assert store.try_lock_x_token_refresh(NOW, NOW + timedelta(seconds=30))
    assert not store.try_lock_x_token_refresh(NOW + timedelta(seconds=10), NOW)
    # 期限が過ぎた印は取り直せる(更新の途中で落ちた所が印を残しても止まらない)
    later = NOW + timedelta(seconds=31)
    assert store.try_lock_x_token_refresh(later, later + timedelta(seconds=30))

    store.release_x_token_lock()
    assert store.try_lock_x_token_refresh(later, later + timedelta(seconds=30))
    store.save_x_tokens("acc2", "ref2", NOW, later)
    tokens = store.load_x_tokens()
    assert tokens is not None
    assert tokens.refresh_lock_until is None


def test_runtime_has_auth_expired_flag(store: FirestoreStore) -> None:
    store.update_runtime(x_auth_expired=True)
    assert store.get_runtime().x_auth_expired is True
