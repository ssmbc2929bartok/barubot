"""Firestore のベクトル検索(コサイン距離)。検索の対象は3種類のコレクション。"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from google.cloud import firestore
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from google.cloud.firestore_v1.vector import Vector

SearchCollection = Literal["pastPosts", "blogChunks", "answers"]
EMBEDDING_FIELD = "embedding"
DISTANCE_FIELD = "vectorDistance"
MAX_LIMIT = 1000  # Firestore の find_nearest の上限


@dataclass(frozen=True)
class SearchHit:
    doc_id: str
    data: dict[str, Any]  # 文書の項目(`embedding` は除く)
    distance: float  # コサイン距離(0 に近いほど近い)


class VectorSearch(Protocol):
    def find_nearest(
        self, collection: SearchCollection, query: Sequence[float], limit: int
    ) -> list[SearchHit]:
        """近い順に最大 `limit` 件。"""
        ...


class FirestoreVectorSearch:
    def __init__(self, client: firestore.Client) -> None:
        self._client = client

    def find_nearest(
        self, collection: SearchCollection, query: Sequence[float], limit: int
    ) -> list[SearchHit]:
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit は 1〜{MAX_LIMIT}({limit})")
        vector_query = self._client.collection(collection).find_nearest(
            vector_field=EMBEDDING_FIELD,
            query_vector=Vector(list(query)),
            distance_measure=DistanceMeasure.COSINE,
            limit=limit,
            distance_result_field=DISTANCE_FIELD,
        )
        hits: list[SearchHit] = []
        for snapshot in vector_query.stream():
            data = dict(snapshot.to_dict() or {})
            distance = float(data.pop(DISTANCE_FIELD))
            data.pop(EMBEDDING_FIELD, None)
            hits.append(SearchHit(doc_id=snapshot.id, data=data, distance=distance))
        return hits
