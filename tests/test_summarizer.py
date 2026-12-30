import json
import logging
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from google.oauth2 import id_token

from barubot.generation.errors import GenerationCallError
from barubot.storage.firestore_models import RuntimeSettings
from barubot.storage.settings import load_settings
from barubot.storage.summary_store import list_versions, read_version
from barubot.webhook import auth, summarizer
from tests.fakes.bucket import FakeBucket
from tests.fakes.claude import FakeTextGenerator

JST = timezone(timedelta(hours=9))
NOW = datetime(2027, 1, 1, 3, 0, tzinfo=JST)
AUDIENCE = "https://barubot-summarizer.example"
INVOKER = "invoker@demo-barubot.iam.gserviceaccount.com"
GOOD_TOKEN = "good-token"
HEADERS = {"Authorization": f"Bearer {GOOD_TOKEN}"}


class FakeStore:
    def __init__(self) -> None:
        self.runtime = RuntimeSettings()
        self.error: Exception | None = None

    def get_runtime(self) -> RuntimeSettings:
        if self.error:
            raise self.error
        return self.runtime

    def iter_past_post_texts_newest_first(self) -> Iterator[str]:
        yield "過去の投稿"


@pytest.fixture
def claims() -> dict[str, Any]:
    return {"email": INVOKER, "email_verified": True, "aud": AUDIENCE}


@pytest.fixture
def verify_calls(monkeypatch: pytest.MonkeyPatch, claims: dict[str, Any]) -> list[str | None]:
    """google-auth の確かめ関数を差し替える。正しいトークンと audience のときだけ通す。"""
    calls: list[str | None] = []

    def fake_verify(token: str, request: object, audience: str | None = None) -> dict[str, Any]:
        calls.append(audience)
        if token != GOOD_TOKEN:
            raise ValueError("Could not verify token signature")
        if audience != AUDIENCE:
            raise ValueError("Token has wrong audience")
        return claims

    monkeypatch.setattr(id_token, "verify_oauth2_token", fake_verify)
    monkeypatch.setenv("BARUBOT_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("BARUBOT_INVOKER_SA", INVOKER)
    return calls


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    store = FakeStore()
    monkeypatch.setattr(summarizer, "make_store", lambda: store)
    return store


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> FakeBucket:
    bucket = FakeBucket()
    monkeypatch.setattr(summarizer, "make_bucket", lambda: bucket)
    return bucket


@pytest.fixture
def generator(monkeypatch: pytest.MonkeyPatch) -> FakeTextGenerator:
    generator = FakeTextGenerator()
    monkeypatch.setattr(summarizer, "make_generator", lambda: generator)
    monkeypatch.setattr(summarizer, "now", lambda: NOW)
    return generator


@pytest.fixture
def client() -> TestClient:
    return TestClient(summarizer.app)


def _approved() -> RuntimeSettings:
    return RuntimeSettings(summary_approved_at=NOW - timedelta(days=30))


# --- verify_google_oidc ---


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer "}, {"Authorization": "x"}],
)
def test_no_token_is_403(
    client: TestClient, verify_calls: list[str | None], headers: dict[str, str]
) -> None:
    response = client.post("/jobs/summary", headers=headers)

    assert response.status_code == 403
    assert verify_calls == []


def test_bad_token_is_403(client: TestClient, verify_calls: list[str | None]) -> None:
    response = client.post("/jobs/summary", headers={"Authorization": "Bearer bad"})
    assert response.status_code == 403


def test_wrong_audience_is_403(
    client: TestClient, verify_calls: list[str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BARUBOT_AUDIENCE", "https://other.example")

    response = client.post("/jobs/summary", headers=HEADERS)

    assert response.status_code == 403
    assert verify_calls == ["https://other.example"]


def test_wrong_email_is_403(
    client: TestClient,
    verify_calls: list[str | None],
    claims: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    claims["email"] = "someone@example.com"

    with caplog.at_level(logging.WARNING, logger="barubot.webhook.auth"):
        response = client.post("/jobs/summary", headers=HEADERS)

    assert response.status_code == 403
    assert any("email が違う" in r.getMessage() for r in caplog.records)


def test_unverified_email_is_403(
    client: TestClient, verify_calls: list[str | None], claims: dict[str, Any]
) -> None:
    claims["email_verified"] = False
    assert client.post("/jobs/summary", headers=HEADERS).status_code == 403


def test_missing_settings_is_403(
    client: TestClient,
    verify_calls: list[str | None],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("BARUBOT_AUDIENCE")
    monkeypatch.setattr(auth, "load_settings", lambda: load_settings(tmp_path))
    assert client.post("/jobs/summary", headers=HEADERS).status_code == 403


# --- /jobs/summary ---


def test_not_approved_does_nothing(
    client: TestClient,
    verify_calls: list[str | None],
    store: FakeStore,
    bucket: FakeBucket,
    generator: FakeTextGenerator,
) -> None:
    bucket.write_text("summary/2026-12-01.md", "初回")

    response = client.post("/jobs/summary", headers=HEADERS)

    assert response.status_code == 204
    assert response.content == b""
    assert generator.calls == []
    assert len(list_versions(bucket)) == 1


def test_approved_adds_version(
    client: TestClient,
    verify_calls: list[str | None],
    store: FakeStore,
    bucket: FakeBucket,
    generator: FakeTextGenerator,
) -> None:
    store.runtime = _approved()
    for day in ("2026-10-01", "2026-11-01", "2026-12-01"):
        bucket.write_text(f"summary/{day}.md", day)
    generator.responses = [json.dumps({"text": "## 1月"}, ensure_ascii=False)]

    response = client.post("/jobs/summary", headers=HEADERS)

    assert response.status_code == 204
    assert response.content == b""
    assert read_version(bucket, 0) == (date(2027, 1, 1), "## 1月")
    assert [p for _, p in list_versions(bucket)] == [
        "summary/2027-01-01.md",
        "summary/2026-12-01.md",
        "summary/2026-11-01.md",
    ]


def test_generation_error_is_500(
    client: TestClient,
    verify_calls: list[str | None],
    store: FakeStore,
    bucket: FakeBucket,
    generator: FakeTextGenerator,
) -> None:
    store.runtime = _approved()
    bucket.write_text("summary/2026-12-01.md", "前の版")
    generator.responses = [GenerationCallError("落ちた")]

    response = client.post("/jobs/summary", headers=HEADERS)

    assert response.status_code == 500
    assert response.content == b""
    assert list_versions(bucket) == [(date(2026, 12, 1), "summary/2026-12-01.md")]


def test_store_error_is_500(
    client: TestClient,
    verify_calls: list[str | None],
    store: FakeStore,
    bucket: FakeBucket,
    generator: FakeTextGenerator,
) -> None:
    store.error = RuntimeError("Firestore に届かない")
    assert client.post("/jobs/summary", headers=HEADERS).status_code == 500
