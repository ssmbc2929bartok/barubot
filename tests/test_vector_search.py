import math

import pytest
from google.cloud import firestore
from google.cloud.firestore_v1.vector import Vector

from barubot.retrieval.vector_search import FirestoreVectorSearch

pytestmark = pytest.mark.emulator


def _unit(angle_degrees: float) -> list[float]:
    """2次元の向きを 1024 次元に埋めたベクトル(残りは 0)。"""
    radians = math.radians(angle_degrees)
    return [math.cos(radians), math.sin(radians)] + [0.0] * 1022


@pytest.mark.parametrize("collection", ["pastPosts", "blogChunks", "answers"])
def test_find_nearest_orders_by_cosine_distance(
    firestore_client: firestore.Client, collection: str
) -> None:
    ref = firestore_client.collection(collection)
    for doc_id, angle in [("far", 90), ("near", 10), ("same", 0), ("opposite", 180)]:
        ref.document(doc_id).set({"text": doc_id, "embedding": Vector(_unit(angle))})

    search = FirestoreVectorSearch(firestore_client)
    hits = search.find_nearest(collection, _unit(0), limit=3)  # type: ignore[arg-type]

    assert [hit.doc_id for hit in hits] == ["same", "near", "far"]
    assert hits[0].data == {"text": "same"}  # embedding と距離は data から外す
    assert hits[0].distance == pytest.approx(0.0, abs=1e-6)
    assert hits[1].distance == pytest.approx(1 - math.cos(math.radians(10)), abs=1e-6)


def test_find_nearest_rejects_bad_limit(firestore_client: firestore.Client) -> None:
    search = FirestoreVectorSearch(firestore_client)
    with pytest.raises(ValueError):
        search.find_nearest("pastPosts", _unit(0), limit=0)
