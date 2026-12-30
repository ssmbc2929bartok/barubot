"""非公開バケットの本物(Cloud Storage)。`BucketStore` を満たす。"""

import builtins
import mimetypes
from pathlib import Path

from google.api_core.exceptions import NotFound
from google.cloud.storage import Client  # type: ignore[import-untyped]


class GcsBucket:
    def __init__(self, client: Client, bucket_name: str) -> None:
        self._client = client
        self._bucket = client.bucket(bucket_name)

    def read_text(self, path: str) -> str:
        try:
            return str(self._bucket.blob(path).download_as_text(encoding="utf-8"))
        except NotFound as error:
            raise FileNotFoundError(path) from error

    def write_text(self, path: str, text: str) -> None:
        self._bucket.blob(path).upload_from_string(
            text.encode("utf-8"), content_type="text/plain; charset=utf-8"
        )

    def upload_file(self, path: str, local_path: Path) -> None:
        content_type = mimetypes.guess_type(local_path.name)[0] or "application/octet-stream"
        self._bucket.blob(path).upload_from_filename(str(local_path), content_type=content_type)

    def list(self, prefix: str) -> builtins.list[str]:
        blobs = self._client.list_blobs(self._bucket, prefix=prefix)
        return sorted(str(blob.name) for blob in blobs)

    def delete(self, path: str) -> None:
        try:
            self._bucket.blob(path).delete()
        except NotFound as error:
            raise FileNotFoundError(path) from error

    def exists(self, path: str) -> bool:
        return bool(self._bucket.blob(path).exists())
