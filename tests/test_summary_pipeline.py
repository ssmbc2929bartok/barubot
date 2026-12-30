import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from google.cloud import firestore

from barubot.generation.errors import GenerationCallError, GenerationOutputError
from barubot.pipelines.summary import (
    MAX_INPUT_TOKENS,
    ORDER_HEADING,
    SEPARATOR,
    NoPastPostsError,
    collect_recent_texts,
    create_summary,
)
from barubot.storage.firestore_models import PastPost
from barubot.storage.firestore_store import FirestoreStore
from tests.fakes.claude import FakeTextGenerator

JST = timezone(timedelta(hours=9))


class Reader:
    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.read = 0

    def iter_past_post_texts_newest_first(self) -> Iterator[str]:
        for text in self.texts:
            self.read += 1
            yield text


def _ok(text: str = "## 傾向\n- 音楽") -> str:
    return json.dumps({"text": text}, ensure_ascii=False)


def test_collect_recent_texts_stops_before_limit() -> None:
    texts = ["あ" * 10, "い" * 10, "う" * 10]
    sep = len(SEPARATOR)

    assert collect_recent_texts(texts, 20 + sep) == texts[:2]
    assert collect_recent_texts(texts, 20 + sep - 1) == texts[:1]
    assert collect_recent_texts(texts, 30 + 2 * sep) == texts


def test_create_summary_uses_newest_posts_up_to_50000_tokens() -> None:
    # 1件 10,000 字。区切りも数えるので 4 件まで(5件目で 50,000 を超える)
    texts = [str(i) * 10_000 for i in range(1, 8)]
    reader = Reader(texts)
    generator = FakeTextGenerator([_ok()])

    assert create_summary(None, reader, generator) == "## 傾向\n- 音楽"

    user = generator.calls[0].user
    assert user == SEPARATOR.join(texts[:4])
    assert len(user) <= MAX_INPUT_TOKENS
    assert reader.read == 5  # 超えた所で読むのをやめる


def test_create_summary_prompt_has_rules_and_no_order() -> None:
    generator = FakeTextGenerator([_ok()])
    create_summary(None, Reader(["投稿"]), generator)

    system = generator.calls[0].system
    assert "個人名" in system
    assert "個別の出来事" in system
    assert '"text"' in system
    assert ORDER_HEADING not in system


def test_create_summary_adds_order_at_end() -> None:
    generator = FakeTextGenerator([_ok()])
    create_summary("音楽の話を厚めに", Reader(["投稿"]), generator)

    assert generator.calls[0].system.endswith(f"{ORDER_HEADING}\n音楽の話を厚めに")


@pytest.mark.parametrize(
    "output",
    ["壊れた{", '{"text": "a", "extra": 1}', '{"summary": "a"}', '{"text": ""}', "[]"],
)
def test_create_summary_bad_json_raises(output: str) -> None:
    with pytest.raises(GenerationOutputError):
        create_summary(None, Reader(["投稿"]), FakeTextGenerator([output]))


def test_create_summary_call_error_passes_through() -> None:
    with pytest.raises(GenerationCallError):
        create_summary(None, Reader(["投稿"]), FakeTextGenerator([GenerationCallError("x")]))


def test_create_summary_without_posts_does_not_call_ai() -> None:
    generator = FakeTextGenerator()
    with pytest.raises(NoPastPostsError):
        create_summary(None, Reader([]), generator)
    assert generator.calls == []


@pytest.mark.emulator
def test_firestore_reads_texts_newest_first(firestore_client: firestore.Client) -> None:
    store = FirestoreStore(firestore_client, reply_log_retention_days=90)
    base = datetime(2026, 12, 1, tzinfo=JST)
    store.set_past_posts(
        [
            (
                str(i),
                PastPost(
                    text=f"投稿{i}",
                    posted_at=base + timedelta(days=i),
                    embedding=[0.1] * 1024,
                    source="archive",
                ),
            )
            for i in (2, 0, 3, 1)
        ]
    )

    assert list(store.iter_past_post_texts_newest_first()) == ["投稿3", "投稿2", "投稿1", "投稿0"]
