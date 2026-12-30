"""T05 の結合テスト(Firestore エミュレータ):材料の読み出し、返信の流れ、回答集の埋め込みの同期。"""

import pytest
from google.cloud import firestore

from barubot.pipelines.answer_sync import sync_answer_embeddings, text_hash
from barubot.pipelines.generation_flows import create_reply
from barubot.retrieval.vector_search import FirestoreVectorSearch
from barubot.storage.firestore_models import BlogChunk, PastPost
from barubot.storage.firestore_store import FirestoreStore
from tests.fakes.voyage import FakeEmbedder, vector_for
from tests.generation_helpers import RoutingGenerator, answer, days_ago, deps, reply

pytestmark = pytest.mark.emulator


@pytest.fixture
def store(firestore_client: firestore.Client) -> FirestoreStore:
    return FirestoreStore(firestore_client, reply_log_retention_days=90)


def test_recent_past_posts_and_blog_texts(store: FirestoreStore) -> None:
    for i in range(5):
        source = "latest" if i % 2 else "archive"
        store.set_past_post(
            f"p{i}",
            PastPost(
                text=f"t{i}", posted_at=days_ago(i), embedding=vector_for(f"t{i}"), source=source
            ),
        )
    store.replace_blog_chunks(
        [
            BlogChunk(
                text="本文",
                embedding=vector_for("本文"),
                article_url="u",
                heading="見出し",
                order=0,
            )
        ]
    )

    assert [p.id for p in store.list_recent_past_posts(3)] == ["p0", "p1", "p2"]
    assert [p.id for p in store.list_recent_past_posts(10, source="latest")] == ["p1", "p3"]
    assert store.list_recent_past_posts(1)[0].posted_at == days_ago(0)
    (chunk,) = store.list_blog_chunk_texts()
    assert (chunk.text, chunk.heading, chunk.article_url) == ("本文", "見出し", "u")


def test_reply_uses_firestore_search(
    firestore_client: firestore.Client, store: FirestoreStore
) -> None:
    answers = [answer(1, situation="猫を飼った"), answer(2, situation="雨が降った")]
    embedder = FakeEmbedder()
    sync_answer_embeddings(answers, embedder, store)
    store.set_past_post(
        "p1",
        PastPost(
            text="猫かわいい",
            posted_at=days_ago(3),
            embedding=vector_for("猫かわいい"),
            source="archive",
        ),
    )
    store.replace_blog_chunks(
        [
            BlogChunk(
                text="猫の記事",
                embedding=vector_for("猫の記事"),
                article_url="u",
                heading="猫",
                order=0,
            )
        ]
    )
    generator = RoutingGenerator()
    generator.add("reply", reply("猫いいよね"))
    d = deps(
        generator,
        store=store,  # type: ignore[arg-type]
        search=FirestoreVectorSearch(firestore_client),  # type: ignore[arg-type]
        embedder=embedder,
        answers=answers,
    )
    result = create_reply(d, "猫飼ってる?", None, None)

    assert result.text == "猫いいよね"
    user = generator.of("reply")[0].user
    assert "猫を飼った" in user and "雨が降った" in user
    assert "猫かわいい" in user and "猫の記事" in user
    assert embedder.calls[-1] == ("query", ["猫飼ってる?"])


def test_sync_answer_embeddings_only_changed_and_deletes_removed(store: FirestoreStore) -> None:
    embedder = FakeEmbedder()
    first = [answer(1), answer(2), answer(3, ng=True)]
    result = sync_answer_embeddings(first, embedder, store)
    assert (result.embedded, result.deleted, result.unchanged) == (["Q-0001", "Q-0002"], [], 0)

    changed = answer(2).model_copy(update={"answer": "直した答え"})
    result = sync_answer_embeddings([answer(1), changed, answer(4)], embedder, store)
    assert (result.embedded, result.deleted, result.unchanged) == (["Q-0002", "Q-0004"], [], 1)
    assert embedder.calls[-1] == ("document", ["場面2\n直した答え", "場面4\n答え4"])

    result = sync_answer_embeddings([changed], embedder, store)
    assert result.deleted == ["Q-0001", "Q-0004"]
    stored = dict(store.list_answer_embeddings())
    assert list(stored) == ["Q-0002"]
    assert stored["Q-0002"].text_hash == text_hash(changed)
    assert stored["Q-0002"].embedding == pytest.approx(vector_for("場面2\n直した答え"))
