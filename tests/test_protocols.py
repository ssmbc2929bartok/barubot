"""本物と偽物の両方が、部品の Protocol を満たすこと(mypy がこのファイルで確かめる)。"""

from barubot.generation.admin_cost import AdminCostReporter, CostReporter
from barubot.generation.claude import ClaudeGenerator, TextGenerator
from barubot.retrieval.embedder import Embedder, VoyageEmbedder
from barubot.retrieval.vector_search import FirestoreVectorSearch, VectorSearch
from barubot.storage.bucket import BucketStore
from barubot.storage.bucket_gcs import GcsBucket
from barubot.storage.firestore_store import FirestoreStore
from barubot.storage.github import AutoCommitter, GitHubCommitter
from barubot.storage.tasks import CloudTasksQueue, TaskQueue
from barubot.x_client.auth import AccessTokenProvider, TokenStore, XTokenRefresher
from barubot.x_client.client import XApiClient, XClient
from tests.fakes.admin_cost import FakeCostReporter
from tests.fakes.bucket import FakeBucket
from tests.fakes.claude import FakeTextGenerator
from tests.fakes.github import FakeAutoCommitter
from tests.fakes.tasks import FakeTaskQueue
from tests.fakes.voyage import FakeEmbedder
from tests.fakes.x import FakeAccessToken, FakeXClient


def _real(
    bucket: GcsBucket,
    queue: CloudTasksQueue,
    committer: GitHubCommitter,
    generator: ClaudeGenerator,
    cost: AdminCostReporter,
    embedder: VoyageEmbedder,
    search: FirestoreVectorSearch,
) -> tuple[
    BucketStore, TaskQueue, AutoCommitter, TextGenerator, CostReporter, Embedder, VectorSearch
]:
    return bucket, queue, committer, generator, cost, embedder, search


def _real_x(
    client: XApiClient, refresher: XTokenRefresher, store: FirestoreStore
) -> tuple[XClient, AccessTokenProvider, TokenStore]:
    # storage の Firestore の部品が、x_client のトークンの置き場所の型を満たす
    return client, refresher, store


def test_fakes_satisfy_protocols() -> None:
    bucket: BucketStore = FakeBucket()
    queue: TaskQueue = FakeTaskQueue()
    committer: AutoCommitter = FakeAutoCommitter()
    generator: TextGenerator = FakeTextGenerator()
    cost: CostReporter = FakeCostReporter()
    embedder: Embedder = FakeEmbedder()
    x_client: XClient = FakeXClient()
    tokens: AccessTokenProvider = FakeAccessToken()
    assert all(
        x is not None
        for x in (bucket, queue, committer, generator, cost, embedder, x_client, tokens)
    )
    assert callable(_real)
    assert callable(_real_x)
