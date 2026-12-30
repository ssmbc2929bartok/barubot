from pathlib import Path

import pytest

from barubot.storage.bucket import BucketStore
from tests.fakes.bucket import FakeBucket


@pytest.fixture
def bucket() -> BucketStore:
    return FakeBucket()


def test_write_and_overwrite(bucket: BucketStore) -> None:
    bucket.write_text("summary/a.md", "1")
    bucket.write_text("summary/a.md", "2")

    assert bucket.read_text("summary/a.md") == "2"
    assert bucket.exists("summary/a.md")


def test_list_by_prefix_in_order(bucket: BucketStore) -> None:
    for path in ["summary/b.md", "other/a.md", "summary/a.md"]:
        bucket.write_text(path, "")

    assert bucket.list("summary/") == ["summary/a.md", "summary/b.md"]


def test_delete(bucket: BucketStore) -> None:
    bucket.write_text("a", "")
    bucket.delete("a")

    assert not bucket.exists("a")


def test_missing(bucket: BucketStore) -> None:
    with pytest.raises(FileNotFoundError):
        bucket.read_text("a")
    with pytest.raises(FileNotFoundError):
        bucket.delete("a")


def test_upload_file(tmp_path: Path) -> None:
    local = tmp_path / "x.zip"
    local.write_bytes(b"PK\x03\x04")
    bucket = FakeBucket()
    bucket.upload_file("archive/x.zip", local)
    bucket.upload_file("archive/x.zip", local)  # 上書き

    assert bucket.uploads == {"archive/x.zip": b"PK\x03\x04"}
    assert bucket.list("archive/") == ["archive/x.zip"]
    assert bucket.exists("archive/x.zip")
