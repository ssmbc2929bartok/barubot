"""summarizer サービス:月1回、Cloud Scheduler から呼ばれて話題の傾向の要約を新しい版として作る。"""

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Response, status
from google.cloud import firestore
from google.cloud.storage import Client as StorageClient  # type: ignore[import-untyped]

from barubot.generation.claude import ClaudeGenerator, TextGenerator, create_client
from barubot.pipelines.summary import create_summary
from barubot.storage.bucket import BucketStore
from barubot.storage.bucket_gcs import GcsBucket
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.settings import load_settings
from barubot.storage.summary_store import add_version
from barubot.webhook.auth import verify_google_oidc

JST = ZoneInfo("Asia/Tokyo")
# 要約では使わないが、FirestoreStore を作るのに要る値(返信の記録の保存日数)
_UNUSED_RETENTION_DAYS = 1

logger = logging.getLogger(__name__)
app = FastAPI()


# --- 本物の部品の組み立て(テストでは差し替える) ---


def _require(value: str | None, name: str) -> str:
    if not value:
        raise RuntimeError(f"環境変数 {name} がない")
    return value


def make_store() -> FirestoreStore:
    project = _require(load_settings().gcp_project_id, "GCP_PROJECT_ID")
    return FirestoreStore(firestore.Client(project=project), _UNUSED_RETENTION_DAYS)


def make_bucket() -> BucketStore:
    settings = load_settings()
    project = _require(settings.gcp_project_id, "GCP_PROJECT_ID")
    bucket = _require(settings.barubot_bucket, "BARUBOT_BUCKET")
    return GcsBucket(StorageClient(project=project), bucket)


def make_generator() -> TextGenerator:
    api_key = _require(load_settings().anthropic_api_key, "ANTHROPIC_API_KEY")
    return ClaudeGenerator(create_client(api_key))


def now() -> datetime:
    return datetime.now(JST)


# --- 入口 ---


@app.post(
    "/jobs/summary",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_google_oidc)],
)
def run_summary_job() -> Response:
    """初回の要約が OK 済みなら、新しい版を作る。失敗は 500(Cloud Scheduler の再試行に乗る)。"""
    try:
        store = make_store()
        if store.get_runtime().summary_approved_at is None:
            logger.info("初回の要約がまだ OK されていないので、書き直さない")
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        text = create_summary(None, store, make_generator())
        add_version(make_bucket(), text, now().astimezone(JST).date())
    except Exception:
        logger.exception("月1回の要約に失敗した")
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)
    logger.info("要約の新しい版を作った")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
