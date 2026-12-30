"""回答集の埋め込みの同期(T05 3.)。`data/answers.json` と Firestore の `answers` を揃える。

`isNg` が偽のものについて、`textHash`(シチュエーションと回答をつなげた文の SHA-256)が
変わったもの・新しいものだけ埋め込みを作り直し、ファイルから消えたものは消す。
T06 の check・learn の開始時と、T10 の deploy の前に呼ぶ。
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from barubot.pipelines.embedding import embed_in_batches
from barubot.pipelines.progress import Progress, no_progress
from barubot.retrieval.embedder import Embedder
from barubot.storage.data_files import Answer
from barubot.storage.firestore_models import AnswerEmbedding


class AnswerEmbeddingStore(Protocol):
    def list_answer_embeddings(self) -> list[tuple[str, AnswerEmbedding]]: ...

    def set_answer_embedding(self, answer_id: str, answer: AnswerEmbedding) -> None: ...

    def delete_answer_embedding(self, answer_id: str) -> None: ...


@dataclass(frozen=True)
class SyncResult:
    embedded: list[str]
    deleted: list[str]
    unchanged: int


def answer_text(answer: Answer) -> str:
    """埋め込みを作る文(シチュエーションと回答)。"""
    return f"{answer.situation}\n{answer.answer}"


def text_hash(answer: Answer) -> str:
    return hashlib.sha256(answer_text(answer).encode("utf-8")).hexdigest()


def sync_answer_embeddings(
    answers: Sequence[Answer],
    embedder: Embedder,
    store: AnswerEmbeddingStore,
    progress: Progress = no_progress,
) -> SyncResult:
    current = dict(store.list_answer_embeddings())
    usable = {answer.id: answer for answer in answers if not answer.is_ng}
    changed = [
        answer
        for answer_id, answer in usable.items()
        if answer_id not in current or current[answer_id].text_hash != text_hash(answer)
    ]
    vectors = embed_in_batches(embedder, [answer_text(a) for a in changed], progress)
    for answer, vector in zip(changed, vectors, strict=True):
        store.set_answer_embedding(
            answer.id, AnswerEmbedding(embedding=vector, text_hash=text_hash(answer))
        )
    deleted = sorted(answer_id for answer_id in current if answer_id not in usable)
    for answer_id in deleted:
        store.delete_answer_embedding(answer_id)
    return SyncResult(
        embedded=[a.id for a in changed],
        deleted=deleted,
        unchanged=len(usable) - len(changed),
    )
