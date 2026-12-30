import logging
import random
from collections import Counter

import pytest

from barubot.pipelines.materials import (
    Slot,
    fill,
    half_life_weight,
    select_post_materials,
    select_reply_materials,
    split_budget,
    weighted_order,
)
from barubot.pipelines.prompt_builder import fixed_tokens
from barubot.retrieval.embedder import EmbeddingError
from barubot.retrieval.vector_search import SearchHit
from barubot.storage.firestore_store import BlogChunkText
from tests.fakes.voyage import FakeEmbedder
from tests.generation_helpers import (
    NOW,
    FakeSearch,
    MemoryStore,
    RoutingGenerator,
    answer,
    days_ago,
    deps,
)


def test_split_budget_by_weights() -> None:
    weights: dict[Slot, int] = {"answers": 2, "past_posts": 2, "blog": 1}
    assert split_budget(1000, weights, {"answers", "past_posts", "blog"}) == {
        "answers": 400,
        "past_posts": 400,
        "blog": 200,
    }


def test_split_budget_gives_empty_slot_to_others_in_ratio() -> None:
    weights: dict[Slot, int] = {"answers": 2, "past_posts": 2, "blog": 1}
    assert split_budget(1000, weights, {"answers", "blog"}) == {
        "answers": 666,
        "past_posts": 0,
        "blog": 333,
    }
    assert split_budget(1000, weights, set()) == dict.fromkeys(weights, 0)
    assert split_budget(-5, weights, {"blog"}) == dict.fromkeys(weights, 0)


def test_fill_skips_items_that_do_not_fit() -> None:
    assert fill(["aaa", "bbbbbb", "cc", "d"], len, 6) == ["aaa", "cc", "d"]


def test_half_life_weight() -> None:
    assert half_life_weight(NOW, NOW, 2.5) == 1.0
    assert half_life_weight(days_ago(2.5 * 30.4375), NOW, 2.5) == pytest.approx(0.5)
    assert half_life_weight(days_ago(182.6), NOW, 2.5) == pytest.approx(0.19, abs=0.01)
    assert half_life_weight(days_ago(365.25), NOW, 2.5) == pytest.approx(0.036, abs=0.002)


def test_newer_posts_are_chosen_more_often() -> None:
    rng = random.Random(42)
    posts = {"new": days_ago(0), "half": days_ago(76), "old": days_ago(365)}
    firsts = Counter(
        weighted_order(list(posts), lambda k: half_life_weight(posts[k], NOW, 2.5), rng)[0]
        for _ in range(3000)
    )
    assert firsts["new"] > firsts["half"] > firsts["old"]
    # 重みの比 1 : 0.5 : 0.036 に近い
    assert firsts["new"] / firsts["half"] == pytest.approx(2.0, rel=0.15)


def _store(n_posts: int = 30) -> MemoryStore:
    store = MemoryStore()
    for i in range(n_posts):
        store.posts.append((f"p{i}", f"過去{i}", days_ago(i * 10), "archive"))
    for i in range(30):
        store.posts.append((f"l{i}", f"最新{i}", days_ago(i / 10), "latest"))
    store.blog = [BlogChunkText(f"b{i}", f"ブログ本文{i}", f"見出し{i}", "u") for i in range(5)]
    return store


def test_post_materials_use_no_search_and_exclude_ng_answers() -> None:
    search = FakeSearch()
    embedder = FakeEmbedder()
    d = deps(
        RoutingGenerator(),
        store=_store(),
        search=search,
        embedder=embedder,
        answers=[answer(1), answer(2, ng=True), answer(3)],
    )
    materials = select_post_materials(d.material_context(), "要約")

    assert search.calls == [] and embedder.calls == []
    assert sorted(a.id for a in materials.answers) == ["Q-0001", "Q-0003"]
    assert len(materials.latest_posts) == 25  # 最新ポストは25件
    assert materials.latest_posts[0] == "最新0"
    assert {p.text for p in materials.past_posts} <= {f"過去{i}" for i in range(30)} | {
        f"最新{i}" for i in range(30)
    }
    assert len(materials.blog) == 5
    assert materials.summary == "要約"


def test_slots_are_limited_by_tokens_and_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    d = deps(
        RoutingGenerator(),
        store=_store(400),
        answers=[answer(i, situation="場" * 50) for i in range(1, 400)],
    )
    context = d.material_context()
    small = context.config.model_copy(update={"max_tokens": 4000})
    context = context.__class__(**{**context.__dict__, "config": small})
    materials = select_post_materials(context, None)

    remaining = 4000 - fixed_tokens(materials, "post")
    answers_used = sum(len(f"- 場面:{a.situation}\n  答え:{a.answer}\n") for a in materials.answers)
    past_used = sum(len(f"- {p.text}\n") for p in materials.past_posts)
    blog_used = sum(len(f"### {b.heading}\n{b.text}\n") for b in materials.blog)
    assert answers_used <= remaining * 2 // 5
    assert past_used <= remaining * 2 // 5
    assert blog_used <= remaining // 5
    assert answers_used > remaining * 2 // 5 - 100  # 枠をほぼ使っている


def _hits(prefix: str, n: int, **data: object) -> list[SearchHit]:
    return [SearchHit(f"{prefix}{i}", {**data}, 0.1 * i) for i in range(n)]


def test_reply_searches_three_collections() -> None:
    search = FakeSearch(
        hits={
            "answers": [SearchHit("Q-0002", {}, 0.1), SearchHit("Q-0009", {}, 0.2)],
            "blogChunks": [SearchHit("b", {"heading": "見出し", "text": "近い記事"}, 0.1)],
            "pastPosts": [
                SearchHit(f"p{i}", {"text": f"近い{i}", "postedAt": days_ago(i)}, 0.01 * i)
                for i in range(300)
            ],
        }
    )
    d = deps(RoutingGenerator(), search=search, answers=[answer(1), answer(2), answer(9, ng=True)])
    materials = select_reply_materials(d.material_context(), "相手の発言", "要約", "会話")

    assert sorted(search.calls) == [("answers", 100), ("blogChunks", 100), ("pastPosts", 200)]
    assert [a.id for a in materials.answers] == ["Q-0002"]  # NG(Q-0009)は除く
    assert [b.text for b in materials.blog] == ["近い記事"]
    assert materials.summary == "要約"
    assert materials.conversation == "会話"
    # 過去投稿は、近い順に収まる件数 M の上位 2M 件から抽選する
    texts = [p.text for p in materials.past_posts]
    fit = len(texts)
    assert all(int(t.removeprefix("近い")) < 2 * fit for t in texts)


def test_reply_falls_back_when_voyage_fails(caplog: pytest.LogCaptureFixture) -> None:
    search = FakeSearch()
    embedder = FakeEmbedder(responses=[EmbeddingError("429")])
    d = deps(RoutingGenerator(), store=_store(), search=search, embedder=embedder)
    with caplog.at_level(logging.WARNING):
        materials = select_reply_materials(d.material_context(), "やあ", None, "会話")

    assert search.calls == []
    assert materials.answers and materials.past_posts and materials.blog
    assert "検索なしで材料を選ぶ" in caplog.text
