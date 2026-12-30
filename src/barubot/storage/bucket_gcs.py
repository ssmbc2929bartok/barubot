"""非公開バケットの本物(Cloud Storage)。`BucketStore` を満たす。"""

import builtins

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
