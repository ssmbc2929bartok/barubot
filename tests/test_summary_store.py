from datetime import date

import pytest

from barubot.storage.config import load_config
from barubot.storage.firestore_models import RuntimeSettings
from barubot.storage.summary_store import (
    add_version,
    list_versions,
    read_version,
    replace_latest,
    summary_rate,
)
from tests.fakes.bucket import FakeBucket


def _bucket(*days: str) -> FakeBucket:
    bucket = FakeBucket()
    for day in days:
        bucket.write_text(f"summary/{day}.md", f"要約 {day}")
    return bucket


def test_list_versions_newest_first_and_ignores_other_names() -> None:
    bucket = _bucket("2026-10-01", "2026-12-01", "2026-11-01")
    bucket.write_text("summary/memo.txt", "関係ない")
    bucket.write_text("checks/0001.json", "{}")

    assert list_versions(bucket) == [
        (date(2026, 12, 1), "summary/2026-12-01.md"),
        (date(2026, 11, 1), "summary/2026-11-01.md"),
        (date(2026, 10, 1), "summary/2026-10-01.md"),
    ]


def test_read_version() -> None:
    bucket = _bucket("2026-11-01", "2026-12-01")

    assert read_version(bucket, 0) == (date(2026, 12, 1), "要約 2026-12-01")
    assert read_version(bucket, 1) == (date(2026, 11, 1), "要約 2026-11-01")
    with pytest.raises(LookupError):
        read_version(bucket, 2)


def test_read_version_without_any_version() -> None:
    with pytest.raises(LookupError):
        read_version(FakeBucket(), 0)


def test_replace_latest_renames_to_today() -> None:
    bucket = _bucket("2026-11-01", "2026-12-01")

    replace_latest(bucket, "新しい要約", date(2026, 12, 30))

    assert [p for _, p in list_versions(bucket)] == [
        "summary/2026-12-30.md",
        "summary/2026-11-01.md",
    ]
    assert bucket.read_text("summary/2026-12-30.md") == "新しい要約"


def test_replace_latest_same_day_overwrites() -> None:
    bucket = _bucket("2026-11-01", "2026-12-30")

    replace_latest(bucket, "新しい要約", date(2026, 12, 30))

    assert len(list_versions(bucket)) == 2
    assert read_version(bucket, 0) == (date(2026, 12, 30), "新しい要約")


def test_replace_latest_without_version_writes_new() -> None:
    bucket = FakeBucket()

    replace_latest(bucket, "初回", date(2026, 12, 30))

    assert list_versions(bucket) == [(date(2026, 12, 30), "summary/2026-12-30.md")]


def test_replace_latest_writes_before_deleting() -> None:
    class FailingDelete(FakeBucket):
        def delete(self, path: str) -> None:
            raise OSError("消せない")

    bucket = FailingDelete()
    bucket.write_text("summary/2026-12-01.md", "古い")

    with pytest.raises(OSError):
        replace_latest(bucket, "新しい", date(2026, 12, 30))
    assert bucket.read_text("summary/2026-12-30.md") == "新しい"


def test_add_version_keeps_three() -> None:
    bucket = _bucket("2026-09-01", "2026-10-01", "2026-11-01")

    add_version(bucket, "12月", date(2026, 12, 1))

    assert [p for _, p in list_versions(bucket)] == [
        "summary/2026-12-01.md",
        "summary/2026-11-01.md",
        "summary/2026-10-01.md",
    ]
    assert not bucket.exists("summary/2026-09-01.md")


def test_add_version_removes_every_older_one() -> None:
    bucket = _bucket("2026-07-01", "2026-08-01", "2026-09-01", "2026-10-01", "2026-11-01")

    add_version(bucket, "12月", date(2026, 12, 1))

    assert len(list_versions(bucket)) == 3


def test_add_version_same_day_overwrites() -> None:
    bucket = _bucket("2026-10-01", "2026-11-01", "2026-12-01")

    add_version(bucket, "上書き", date(2026, 12, 1))

    assert len(list_versions(bucket)) == 3
    assert read_version(bucket, 0) == (date(2026, 12, 1), "上書き")
    assert bucket.exists("summary/2026-10-01.md")


def test_summary_rate_uses_initial_rate_when_missing() -> None:
    initial = load_config().summary.initial_rate
    assert summary_rate(RuntimeSettings(), initial) == initial


def test_summary_rate_uses_runtime_value() -> None:
    assert summary_rate(RuntimeSettings(summary_rate=0.1), 0.3) == 0.1
    assert summary_rate(RuntimeSettings(summary_rate=0.0), 0.3) == 0.0
