from pathlib import Path
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound

from barubot.storage.bucket_gcs import GcsBucket


@pytest.fixture
def client() -> MagicMock:
    return MagicMock()


def _blob(client: MagicMock) -> MagicMock:
    blob: MagicMock = client.bucket.return_value.blob.return_value
    return blob


def test_read_write(client: MagicMock) -> None:
    bucket = GcsBucket(client, "barubot-private")
    _blob(client).download_as_text.return_value = "中身"

    assert bucket.read_text("summary/2026-12-01.md") == "中身"
    bucket.write_text("summary/2026-12-01.md", "新しい")

    client.bucket.assert_called_once_with("barubot-private")
    _blob(client).upload_from_string.assert_called_once()
    assert _blob(client).upload_from_string.call_args.args[0] == "新しい".encode()


def test_missing_file_raises_file_not_found(client: MagicMock) -> None:
    bucket = GcsBucket(client, "b")
    _blob(client).download_as_text.side_effect = NotFound("なし")  # type: ignore[no-untyped-call]
    _blob(client).delete.side_effect = NotFound("なし")  # type: ignore[no-untyped-call]

    with pytest.raises(FileNotFoundError):
        bucket.read_text("x")
    with pytest.raises(FileNotFoundError):
        bucket.delete("x")


def test_list_is_sorted(client: MagicMock) -> None:
    names = ["summary/2026-12-01.md", "summary/2026-10-01.md", "summary/2026-11-01.md"]
    blobs = []
    for name in names:
        blob = MagicMock()
        blob.name = name
        blobs.append(blob)
    client.list_blobs.return_value = blobs

    assert GcsBucket(client, "b").list("summary/") == sorted(names)
    assert client.list_blobs.call_args.kwargs["prefix"] == "summary/"


def test_exists(client: MagicMock) -> None:
    _blob(client).exists.return_value = False
    assert GcsBucket(client, "b").exists("x") is False


def test_upload_file_sends_bytes_from_path(client: MagicMock, tmp_path: Path) -> None:
    archive = tmp_path / "x.zip"
    archive.write_bytes(b"PK")
    GcsBucket(client, "b").upload_file("archive/x.zip", archive)

    client.bucket.return_value.blob.assert_called_with("archive/x.zip")
    _blob(client).upload_from_filename.assert_called_once_with(
        str(archive), content_type="application/zip"
    )
