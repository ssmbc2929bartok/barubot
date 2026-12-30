"""T05 のテストの土台:指示文の種類ごとに応答を仕込める AI の偽物、メモリの材料置き場。"""

import json
import random
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from barubot.generation.prompt_files import load_prompt
from barubot.pipelines.generation_data import GenerationData
from barubot.pipelines.generation_flows import GenerationDeps
from barubot.retrieval.vector_search import SearchCollection, SearchHit
from barubot.storage.config import load_config
from barubot.storage.data_files import Answer, Behavior, FixedText, NgTopic, Rule
from barubot.storage.firestore_store import BlogChunkText, PastPostText
from tests.fakes.voyage import FakeEmbedder

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
KINDS = ("reply", "post", "call", "check", "apology", "translate", "auto_add", "name_check")


@dataclass
class Call:
    kind: str
    user: str


@dataclass
class RoutingGenerator:
    """指示文(system)を見て種類を決め、種類ごとの列から応答を返す。

    検査は、列が空なら合格を返す。
    """

    queues: dict[str, list[str | Exception]] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self._systems = {load_prompt(kind): kind for kind in KINDS}

    def add(self, kind: str, *responses: str | Exception) -> None:
        self.queues.setdefault(kind, []).extend(responses)

    def generate(self, system: str, user: str, max_tokens: int) -> str:
        kind = self._systems[system]
        with self._lock:
            self.calls.append(Call(kind, user))
            queue = self.queues.get(kind, [])
            if not queue:
                if kind == "check":
                    return passed()
                raise AssertionError(f"{kind} の応答が仕込まれていない")
            response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def of(self, kind: str) -> list[Call]:
        return [call for call in self.calls if call.kind == kind]


def text(value: str) -> str:
    return json.dumps({"text": value}, ensure_ascii=False)


def reply(value: str, **overrides: Any) -> str:
    data: dict[str, Any] = {
        "text": value,
        "language": "ja",
        "isHint": False,
        "isSeriousStop": False,
        "isStopRequest": False,
        "stopTarget": "unknown",
        "matchedNgTopicId": None,
        **overrides,
    }
    return json.dumps(data, ensure_ascii=False)


def passed() -> str:
    return json.dumps({"passed": True, "kind": [], "matchedIds": [], "reason": ""})


def failed(reason: str, *kinds: str, ids: Sequence[str] = ()) -> str:
    return json.dumps(
        {"passed": False, "kind": list(kinds), "matchedIds": list(ids), "reason": reason},
        ensure_ascii=False,
    )


@dataclass
class MemoryStore:
    """材料置き場の偽物(本物の Firestore は test_generation_emulator.py で確かめる)。"""

    posts: list[tuple[str, str, datetime, Literal["archive", "latest"]]] = field(
        default_factory=list
    )
    blog: list[BlogChunkText] = field(default_factory=list)

    def list_recent_past_posts(
        self, limit: int, source: Literal["archive", "latest"] | None = None
    ) -> list[PastPostText]:
        rows = [p for p in self.posts if source is None or p[3] == source]
        rows.sort(key=lambda p: p[2], reverse=True)
        return [PastPostText(i, t, when) for i, t, when, _ in rows[:limit]]

    def list_blog_chunk_texts(self) -> list[BlogChunkText]:
        return list(self.blog)


@dataclass
class FakeSearch:
    """近い順の結果を、コレクションごとにそのまま返す。"""

    hits: dict[str, list[SearchHit]] = field(default_factory=dict)
    calls: list[tuple[str, int]] = field(default_factory=list)

    def find_nearest(
        self, collection: SearchCollection, query: Sequence[float], limit: int
    ) -> list[SearchHit]:
        self.calls.append((collection, limit))
        return self.hits.get(collection, [])[:limit]


def answer(n: int, *, ng: bool = False, situation: str | None = None) -> Answer:
    return Answer(
        id=f"Q-{n:04d}",
        situation=situation or f"場面{n}",
        answer="" if ng else f"答え{n}",
        is_ng=ng,
        source="init",
        answered_at=NOW,
        memo="",
        category="日常",
    )


def fixed(prefix: str, *texts: str, enabled: bool = True) -> list[FixedText]:
    return [
        FixedText(id=f"{prefix}-{i:04d}", text=t, added_at=NOW, memo="", enabled=enabled)
        for i, t in enumerate(texts, start=1)
    ]


def ng_topic(n: int, topic: str, behavior: Behavior | None = None) -> NgTopic:
    return NgTopic(
        id=f"NG-{n:04d}",
        topic=topic,
        description="",
        behavior=behavior or Behavior(type="none", text=None),
        source="manual",
        added_at=NOW,
        memo="",
        enabled=True,
    )


def rule(n: int, value: str) -> Rule:
    return Rule(
        id=f"R-{n:04d}", rule=value, description="", source="manual", added_at=NOW, memo="",
        enabled=True,
    )  # fmt: skip


def data(**overrides: Any) -> GenerationData:
    base: dict[str, Any] = {
        "persona": "ばるぼっとの設定文",
        "answers": [answer(1), answer(2)],
        "ng_topics": [ng_topic(1, "仕事の愚痴")],
        "rules": [rule(1, "やっていないことを、やったと言わない")],
        "aizuchi": fixed("A", "なるほど"),
        "ng_common": fixed("C", "その話はやめとくね"),
        "apology": fixed("S", "ごめんね"),
    }
    base.update(overrides)
    return GenerationData(**base)


def deps(
    generator: RoutingGenerator,
    *,
    store: MemoryStore | None = None,
    search: FakeSearch | None = None,
    embedder: FakeEmbedder | None = None,
    seed: int = 1,
    **data_overrides: Any,
) -> GenerationDeps:
    return GenerationDeps(
        generator=generator,
        embedder=embedder or FakeEmbedder(),
        search=search or FakeSearch(),
        store=store or MemoryStore(),
        data=data(**data_overrides),
        config=load_config(),
        rng=random.Random(seed),
        now=lambda: NOW,
    )


def days_ago(days: float) -> datetime:
    return NOW - timedelta(days=days)
