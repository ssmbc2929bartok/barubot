"""読ませる材料を選ぶ(設計書 5. 生成の種類と読ませる材料・過去投稿の重み、T05 3.)。

材料の合計は `material.max_tokens`。全文を読ませる材料を先に入れ、残りを回答集・過去投稿・
ブログの重みで分ける。材料のない枠は、残りの材料に元の割合どおり回す。
"""

import logging
import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from barubot.generation.tokens import estimate_tokens
from barubot.pipelines.generation_data import GenerationData
from barubot.pipelines.prompt_builder import (
    BlogText,
    Materials,
    Mode,
    PastText,
    fixed_tokens,
    format_answer,
    format_blog,
    format_past,
)
from barubot.retrieval.embedder import Embedder, EmbeddingError
from barubot.retrieval.vector_search import VectorSearch
from barubot.storage.config import MaterialConfig
from barubot.storage.data_files import Answer
from barubot.storage.firestore_store import BlogChunkText, PastPostText

logger = logging.getLogger(__name__)

Slot = Literal["answers", "past_posts", "blog"]
DAYS_PER_MONTH = 30.4375
REPLY_PAST_SEARCH = 200  # 返信:過去投稿を近い順に取る件数
REPLY_OTHER_SEARCH = 100  # 返信:回答集・ブログを近い順に取る件数
POST_PAST_RECENT = 500  # 雑談投稿:過去投稿を新しい順に読む件数


class MaterialStore(Protocol):
    def list_recent_past_posts(
        self, limit: int, source: Literal["archive", "latest"] | None = None
    ) -> list[PastPostText]: ...

    def list_blog_chunk_texts(self) -> list[BlogChunkText]: ...


@dataclass(frozen=True)
class MaterialContext:
    data: GenerationData
    store: MaterialStore
    embedder: Embedder
    search: VectorSearch
    config: MaterialConfig
    latest_count: int
    rng: random.Random
    now: datetime


# --- 枠 ---


def split_budget(remaining: int, weights: dict[Slot, int], available: set[Slot]) -> dict[Slot, int]:
    """残りの枠を重みで分ける。材料のない枠には配らず、その分を残りに元の割合どおり回す。"""
    live = {slot: weight for slot, weight in weights.items() if slot in available}
    total = sum(live.values())
    budgets: dict[Slot, int] = dict.fromkeys(weights, 0)
    if total == 0 or remaining <= 0:
        return budgets
    for slot, weight in live.items():
        budgets[slot] = remaining * weight // total
    return budgets


def fill[T](items: Sequence[T], cost: Callable[[T], int], budget: int) -> list[T]:
    """並びの順に、枠に収まるものを入れる(収まらないものは飛ばして先を見る)。"""
    chosen: list[T] = []
    used = 0
    for item in items:
        size = cost(item)
        if used + size <= budget:
            chosen.append(item)
            used += size
    return chosen


def half_life_weight(posted_at: datetime, now: datetime, half_life_months: float) -> float:
    months = max((now - posted_at).total_seconds() / 86400 / DAYS_PER_MONTH, 0.0)
    return float(0.5 ** (months / half_life_months))


def weighted_order[T](
    items: Sequence[T], weight: Callable[[T], float], rng: random.Random
) -> list[T]:
    """重みに比例した確率で、重複なしに抽選した順(Efraimidis-Spirakis)。"""

    def key(item: T) -> float:
        w = weight(item)
        if w <= 0:
            return -math.inf
        return math.log(1.0 - rng.random()) / w

    return sorted(items, key=key, reverse=True)


def _available(
    answers: Sequence[object], past: Sequence[object], blog: Sequence[object]
) -> set[Slot]:
    slots: set[Slot] = set()
    if answers:
        slots.add("answers")
    if past:
        slots.add("past_posts")
    if blog:
        slots.add("blog")
    return slots


def _answer_cost(answer: Answer) -> int:
    return estimate_tokens(format_answer(answer))


def _past_cost(post: PastText) -> int:
    return estimate_tokens(format_past(post))


def _blog_cost(chunk: BlogText) -> int:
    return estimate_tokens(format_blog(chunk))


def _weights(config: MaterialConfig) -> dict[Slot, int]:
    return {
        "answers": config.weight_answers,
        "past_posts": config.weight_past_posts,
        "blog": config.weight_blog,
    }


def _base(context: MaterialContext, summary: str | None, conversation: str | None) -> Materials:
    latest = context.store.list_recent_past_posts(context.latest_count, source="latest")
    return Materials(
        persona=context.data.persona,
        ng_topics=context.data.enabled_ng_topics,
        rules=context.data.enabled_rules,
        summary=summary,
        latest_posts=[post.text for post in latest],
        conversation=conversation,
    )


def _remaining(context: MaterialContext, materials: Materials, mode: Mode) -> int:
    return context.config.max_tokens - fixed_tokens(materials, mode)


# --- 雑談投稿(検索なし) ---


def _unsearched_candidates(
    context: MaterialContext,
) -> tuple[list[Answer], list[PastText], list[BlogText]]:
    answers = list(context.data.usable_answers)
    context.rng.shuffle(answers)
    recent = context.store.list_recent_past_posts(POST_PAST_RECENT)
    half_life = context.config.past_post_half_life_months
    past = weighted_order(
        [PastText(p.text, p.posted_at) for p in recent],
        lambda p: half_life_weight(p.posted_at, context.now, half_life),
        context.rng,
    )
    blog = [BlogText(c.heading, c.text) for c in context.store.list_blog_chunk_texts()]
    context.rng.shuffle(blog)
    return answers, past, blog


def _fill_all(
    context: MaterialContext,
    materials: Materials,
    mode: Mode,
    answers: list[Answer],
    past: list[PastText],
    blog: list[BlogText],
) -> Materials:
    available = _available(answers, past, blog)
    budgets = split_budget(
        _remaining(context, materials, mode), _weights(context.config), available
    )
    materials.answers = fill(answers, _answer_cost, budgets["answers"])
    materials.past_posts = fill(past, _past_cost, budgets["past_posts"])
    materials.blog = fill(blog, _blog_cost, budgets["blog"])
    return materials


def select_post_materials(context: MaterialContext, summary: str | None) -> Materials:
    """雑談投稿・呼ぶ回:回答集はランダム、過去投稿は新しいものを中心に、ブログはランダム。"""
    materials = _base(context, summary, None)
    answers, past, blog = _unsearched_candidates(context)
    return _fill_all(context, materials, "post", answers, past, blog)


# --- 返信(検索あり) ---


def select_reply_materials(
    context: MaterialContext, query: str, summary: str | None, conversation: str
) -> Materials:
    """返信:3種類とも相手の発言に近いものを検索する。Voyage が失敗したら検索なしで選ぶ。"""
    materials = _base(context, summary, conversation)
    try:
        vector = context.embedder.embed_query(query)
    except EmbeddingError as error:
        logger.warning("埋め込みを作れなかったので、検索なしで材料を選ぶ: %s", error)
        answers, past, blog = _unsearched_candidates(context)
        return _fill_all(context, materials, "reply", answers, past, blog)

    by_id = {answer.id: answer for answer in context.data.usable_answers}
    answer_hits = context.search.find_nearest("answers", vector, REPLY_OTHER_SEARCH)
    answers = [by_id[hit.doc_id] for hit in answer_hits if hit.doc_id in by_id]
    blog_hits = context.search.find_nearest("blogChunks", vector, REPLY_OTHER_SEARCH)
    blog = [BlogText(str(h.data["heading"]), str(h.data["text"])) for h in blog_hits]
    past_hits = context.search.find_nearest("pastPosts", vector, REPLY_PAST_SEARCH)
    nearest = [PastText(str(h.data["text"]), h.data["postedAt"]) for h in past_hits]

    available = _available(answers, nearest, blog)
    budgets = split_budget(
        _remaining(context, materials, "reply"), _weights(context.config), available
    )
    materials.answers = fill(answers, _answer_cost, budgets["answers"])
    materials.blog = fill(blog, _blog_cost, budgets["blog"])
    # 過去投稿:近い順に入れて収まる件数 M の、上位「倍率 * M」件を候補にして、重みで抽選する
    fit = len(fill(nearest, _past_cost, budgets["past_posts"]))
    candidates = nearest[: context.config.candidate_multiplier * fit]
    half_life = context.config.past_post_half_life_months
    ordered = weighted_order(
        candidates,
        lambda p: half_life_weight(p.posted_at, context.now, half_life),
        context.rng,
    )
    materials.past_posts = fill(ordered, _past_cost, budgets["past_posts"])
    return materials
