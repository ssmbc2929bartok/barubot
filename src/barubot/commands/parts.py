"""手元のコマンドが使う本物の部品を組み立てる。テストでは、この関数を差し替える。"""

from google.cloud import firestore
from google.cloud.storage import Client as StorageClient  # type: ignore[import-untyped]

from barubot.pipelines.blog_chunks import BlogChunkWriter
from barubot.pipelines.past_posts import PastPostWriter
from barubot.retrieval.embedder import Embedder, VoyageEmbedder
from barubot.storage.blog_source import BlogSource, WordPressBlogSource
from barubot.storage.bucket import BucketStore
from barubot.storage.bucket_gcs import GcsBucket
from barubot.storage.config import load_config
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.settings import Settings, load_settings

# 取り込みでは使わないが、FirestoreStore を作るのに要る値(返信の記録の保存日数)
_UNUSED_RETENTION_DAYS = 1


class MissingSettingError(Exception):
    """秘密情報・環境の値が足りない。"""


def _require(settings: Settings, *names: str) -> list[str]:
    values = [getattr(settings, name) for name in names]
    missing = [name.upper() for name, value in zip(names, values, strict=True) if not value]
    if missing:
        raise MissingSettingError(f"private/.env か環境変数に {', '.join(missing)} がない")
    return [str(value) for value in values]


def make_embedder() -> Embedder:
    (api_key,) = _require(load_settings(), "voyage_api_key")
    return VoyageEmbedder(api_key)


def _firestore_store() -> FirestoreStore:
    (project,) = _require(load_settings(), "gcp_project_id")
    return FirestoreStore(firestore.Client(project=project), _UNUSED_RETENTION_DAYS)


def make_past_post_writer() -> PastPostWriter:
    return _firestore_store()


def make_blog_chunk_writer() -> BlogChunkWriter:
    return _firestore_store()


def make_bucket() -> BucketStore:
    project, bucket = _require(load_settings(), "gcp_project_id", "barubot_bucket")
    return GcsBucket(StorageClient(project=project), bucket)


def make_blog_source() -> BlogSource:
    return WordPressBlogSource(load_config().blog.base_url)
