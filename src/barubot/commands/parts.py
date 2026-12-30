"""手元のコマンドが使う本物の部品を組み立てる。テストでは、この関数を差し替える。"""

from google.cloud import firestore, tasks_v2
from google.cloud.storage import Client as StorageClient  # type: ignore[import-untyped]

from barubot.generation.admin_cost import AdminCostReporter, CostReporter
from barubot.generation.claude import ClaudeGenerator, TextGenerator, create_client
from barubot.pipelines.blog_chunks import BlogChunkWriter
from barubot.pipelines.past_posts import PastPostWriter
from barubot.retrieval.embedder import Embedder, VoyageEmbedder
from barubot.retrieval.vector_search import FirestoreVectorSearch, VectorSearch
from barubot.storage.blog_source import BlogSource, WordPressBlogSource
from barubot.storage.bucket import BucketStore
from barubot.storage.bucket_gcs import GcsBucket
from barubot.storage.config import load_config
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.settings import Settings, load_settings
from barubot.storage.tasks import CloudTasksQueue, TaskQueue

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


def _firestore_client() -> firestore.Client:
    (project,) = _require(load_settings(), "gcp_project_id")
    return firestore.Client(project=project)


def _firestore_store() -> FirestoreStore:
    return FirestoreStore(_firestore_client(), _UNUSED_RETENTION_DAYS)


def make_firestore_store() -> FirestoreStore:
    """手元のコマンドから Firestore を読み書きする(返信の記録は書かないので保存日数は使わない)。"""
    return _firestore_store()


def make_vector_search() -> VectorSearch:
    return FirestoreVectorSearch(_firestore_client())


def make_past_post_writer() -> PastPostWriter:
    return _firestore_store()


def make_blog_chunk_writer() -> BlogChunkWriter:
    return _firestore_store()


def make_bucket() -> BucketStore:
    project, bucket = _require(load_settings(), "gcp_project_id", "barubot_bucket")
    return GcsBucket(StorageClient(project=project), bucket)


def make_blog_source() -> BlogSource:
    return WordPressBlogSource(load_config().blog.base_url)


def make_generator() -> TextGenerator:
    (api_key,) = _require(load_settings(), "anthropic_api_key")
    return ClaudeGenerator(create_client(api_key))


def make_task_queue() -> TaskQueue:
    """`barubot resume` が Cloud Tasks に積む(receiver と同じ宛先・同じ名乗り)。"""
    settings = load_settings()
    project, replier_url, invoker_sa = _require(
        settings, "gcp_project_id", "barubot_replier_url", "barubot_invoker_sa"
    )
    return CloudTasksQueue(
        tasks_v2.CloudTasksClient(),
        project_id=project,
        region=settings.gcp_region,
        queue=settings.barubot_tasks_queue,
        replier_url=replier_url,
        invoker_sa=invoker_sa,
    )


def make_cost_reporter() -> CostReporter:
    """`barubot status` が Claude の今月の使用額を読む(ばるぼっとの API キーの分だけ)。"""
    admin_key, key_id = _require(load_settings(), "anthropic_admin_api_key", "anthropic_api_key_id")
    return AdminCostReporter(admin_key, api_key_id=key_id)
