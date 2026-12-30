"""本番のサービス(replier・poster)が使う本物の部品を組み立てる。テストでは呼び出し側で差し替える。"""

import random
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from google.cloud import firestore
from google.cloud.storage import Client as StorageClient  # type: ignore[import-untyped]

from barubot.generation.admin_cost import AdminCostReporter
from barubot.generation.claude import ClaudeGenerator, create_client
from barubot.pipelines.auto_add import with_auto_added
from barubot.pipelines.generation_data import Summary, load_generation_data
from barubot.pipelines.generation_flows import GenerationDeps
from barubot.pipelines.latest_posts import FetchDeps
from barubot.pipelines.posting import PosterDeps
from barubot.pipelines.replying import ReplierDeps
from barubot.retrieval.embedder import Embedder, VoyageEmbedder
from barubot.retrieval.vector_search import FirestoreVectorSearch
from barubot.storage.blog_source import BlogSource, WordPressBlogSource
from barubot.storage.bucket import BucketStore
from barubot.storage.bucket_gcs import GcsBucket
from barubot.storage.config import load_config
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.github import AutoCommitter, GitHubCommitter
from barubot.storage.settings import Settings, load_settings
from barubot.storage.summary_store import read_version
from barubot.x_client.auth import XTokenRefresher
from barubot.x_client.client import XApiClient

JST = ZoneInfo("Asia/Tokyo")


def now() -> datetime:
    return datetime.now(JST)


def require(settings: Settings, name: str) -> str:
    value = getattr(settings, name)
    if not value:
        raise RuntimeError(f"環境変数 {name.upper()} がない")
    return str(value)


def _store(settings: Settings) -> FirestoreStore:
    client = firestore.Client(project=require(settings, "gcp_project_id"))
    return FirestoreStore(client, load_config().reply_log.retention_days)


def _summary(bucket: BucketStore, store: FirestoreStore) -> Summary | None:
    try:
        _, text = read_version(bucket, 0)
    except LookupError:
        return None
    return Summary(text=text, approved=store.get_runtime().summary_approved_at is not None)


class _Production:
    """replier・poster で共通の本物の部品。"""

    def __init__(self) -> None:
        self.settings = settings = load_settings()
        project = require(settings, "gcp_project_id")
        self.client = firestore.Client(project=project)
        self.store = FirestoreStore(self.client, load_config().reply_log.retention_days)
        self.bucket = GcsBucket(StorageClient(project=project), require(settings, "barubot_bucket"))
        tokens = XTokenRefresher(
            client_id=require(settings, "x_client_id"),
            client_secret=require(settings, "x_client_secret"),
            store=self.store,
            clock=now,
        )
        self.x = XApiClient(tokens)
        self.generator = ClaudeGenerator(create_client(require(settings, "anthropic_api_key")))
        self.embedder = VoyageEmbedder(require(settings, "voyage_api_key"))

    def generation(self) -> GenerationDeps:
        data = load_generation_data(self.bucket)
        return GenerationDeps(
            generator=self.generator,
            embedder=self.embedder,
            search=FirestoreVectorSearch(self.client),
            store=self.store,
            data=with_auto_added(data, self.store.list_auto_added()),
            config=load_config(),
            rng=random.Random(),
            now=now,
        )

    def summary(self) -> Summary | None:
        return _summary(self.bucket, self.store)

    def committer(self) -> GitHubCommitter:
        return GitHubCommitter(
            require(self.settings, "github_token"), require(self.settings, "github_repository")
        )


def make_replier_deps() -> ReplierDeps:
    p = _Production()
    return ReplierDeps(
        store=p.store,
        x=p.x,
        committer=p.committer(),
        generation=p.generation,
        summary=p.summary,
        bot_user_id=require(p.settings, "x_bot_user_id"),
        main_user_id=require(p.settings, "x_main_user_id"),
        now=now,
    )


@dataclass(frozen=True)
class PosterParts:
    """poster の3つの入口が使う部品。"""

    post: PosterDeps
    fetch: FetchDeps
    blog: BlogSource
    embedder: Embedder
    store: FirestoreStore
    committer: AutoCommitter


def make_poster_parts() -> PosterParts:
    p = _Production()
    cost = AdminCostReporter(
        require(p.settings, "anthropic_admin_api_key"),
        api_key_id=require(p.settings, "anthropic_api_key_id"),
    )
    return PosterParts(
        post=PosterDeps(
            store=p.store,
            x=p.x,
            cost=cost,
            generation=p.generation,
            summary=p.summary,
            config=load_config(),
            main_username=require(p.settings, "x_main_username"),
            now=now,
            rng=random.Random(),
        ),
        fetch=FetchDeps(
            store=p.store,
            x=p.x,
            embedder=p.embedder,
            main_user_id=require(p.settings, "x_main_user_id"),
            now=now,
        ),
        blog=WordPressBlogSource(load_config().blog.base_url),
        embedder=p.embedder,
        store=p.store,
        committer=p.committer(),
    )
