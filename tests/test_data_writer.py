import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from barubot.storage.data_files import (
    Answer,
    Behavior,
    NgTopic,
    Rule,
    append_answer,
    append_ng_topic,
    append_rule,
    dumps_records,
    load_answers,
    load_ng_topics,
    load_rules,
    next_id,
)

JST = timezone(timedelta(hours=9))
AT = datetime(2026, 12, 30, 22, 20, tzinfo=JST)


def _answer(answer_id: str = "Q-0001") -> Answer:
    return Answer(
        id=answer_id,
        situation="雨の日に傘を忘れた",
        answer="走る",
        is_ng=False,
        source="init",
        answered_at=AT,
        memo="",
        category="日常",
    )


def _ng_topic(topic_id: str = "NG-0001") -> NgTopic:
    return NgTopic(
        id=topic_id,
        topic="話題",
        description="",
        behavior=Behavior(type="fixed", text="その話はやめとくね"),
        source="manual",
        added_at=AT,
        memo="",
        enabled=True,
    )


def _rule(rule_id: str = "R-0001") -> Rule:
    return Rule(
        id=rule_id,
        rule="決まり",
        description="",
        source="manual",
        added_at=AT,
        memo="",
        enabled=True,
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir()
    for name in ("answers.json", "ng_topics.json", "rules.json"):
        (tmp_path / "data" / name).write_text("[]\n", encoding="utf-8")
    return tmp_path


def test_dumps_records_format() -> None:
    text = dumps_records([_answer()])

    assert text.endswith("]\n")
    assert "雨の日" in text  # ensure_ascii=False
    assert '\n  {\n    "id": "Q-0001",' in text  # 2スペースの字下げ
    # キーは camelCase で、モデルの項目の順
    assert list(json.loads(text)[0]) == [
        "id",
        "situation",
        "answer",
        "isNg",
        "source",
        "answeredAt",
        "memo",
        "category",
    ]
    assert json.loads(text)[0]["answeredAt"] == "2026-12-30T22:20:00+09:00"


def test_dumps_nested_behavior_key_order() -> None:
    item = json.loads(dumps_records([_ng_topic()]))[0]
    assert list(item) == [
        "id",
        "topic",
        "description",
        "behavior",
        "source",
        "addedAt",
        "memo",
        "enabled",
    ]
    assert item["behavior"] == {"type": "fixed", "text": "その話はやめとくね"}


def test_dumps_empty_list() -> None:
    assert dumps_records([]) == "[]\n"


def test_append_answer_round_trip(root: Path) -> None:
    append_answer(_answer("Q-0001"), root)
    append_answer(_answer("Q-X-0001"), root)

    assert [a.id for a in load_answers(root)] == ["Q-0001", "Q-X-0001"]
    assert (root / "data" / "answers.json").read_text(encoding="utf-8") == dumps_records(
        load_answers(root)
    )


def test_append_ng_topic_and_rule(root: Path) -> None:
    append_ng_topic(_ng_topic(), root)
    append_rule(_rule(), root)

    assert load_ng_topics(root) == [_ng_topic()]
    assert load_rules(root) == [_rule()]


def test_append_rejects_duplicate_id(root: Path) -> None:
    append_rule(_rule("R-0001"), root)
    with pytest.raises(ValueError, match="R-0001"):
        append_rule(_rule("R-0001"), root)
    assert len(load_rules(root)) == 1


def test_append_uses_root_from_env(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BARUBOT_ROOT", str(root))
    append_answer(_answer())
    assert len(load_answers(root)) == 1


@pytest.mark.parametrize(
    ("prefix", "ids", "expected"),
    [
        ("Q-", [], "Q-0001"),
        ("Q-", ["Q-0001", "Q-0003"], "Q-0004"),
        # Q- と Q-X- は別の連番
        ("Q-", ["Q-0002", "Q-X-0009"], "Q-0003"),
        ("Q-X-", ["Q-0002", "Q-X-0009"], "Q-X-0010"),
        ("Q-X-", ["Q-0002"], "Q-X-0001"),
        ("NG-X-", ["NG-0005", "NG-X-0001"], "NG-X-0002"),
        ("R-", ["R-0009"], "R-0010"),
        # 形の違うIDは数えない
        ("Q-", ["Q-01", "Q-00001", "QQ-0005"], "Q-0001"),
    ],
)
def test_next_id(prefix: str, ids: list[str], expected: str) -> None:
    assert next_id(prefix, ids) == expected


def test_next_id_overflow() -> None:
    with pytest.raises(ValueError):
        next_id("Q-", ["Q-9999"])


def test_categories_round_trip_and_duplicates(root: Path) -> None:
    from datetime import UTC, datetime

    from barubot.storage.data_files import Category, append_categories, load_categories

    when = datetime(2026, 12, 30, tzinfo=UTC)
    (root / "data" / "categories.json").write_text("[]\n", encoding="utf-8")
    append_categories([Category(name="食べもの", added_at=when)], root)
    append_categories([Category(name="天気", added_at=when)], root)
    assert [c.name for c in load_categories(root)] == ["食べもの", "天気"]
    text = (root / "data" / "categories.json").read_text(encoding="utf-8")
    assert '"addedAt": "2026-12-30T00:00:00Z"' in text
    with pytest.raises(ValueError, match="もうある"):
        append_categories([Category(name="天気", added_at=when)], root)
    (root / "data" / "categories.json").write_text(
        '[{"name": "a", "addedAt": "2026-12-30T00:00:00Z"},'
        ' {"name": "a", "addedAt": "2026-12-30T00:00:00Z"}]',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="重複"):
        load_categories(root)
