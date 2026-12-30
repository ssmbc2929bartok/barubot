import json
from typing import Any

import pytest

from barubot.generation.errors import GenerationOutputError
from barubot.generation.json_output import (
    CheckOutput,
    InitOutput,
    ReplyOutput,
    parse_json_output,
)

REPLY: dict[str, Any] = {
    "text": "やあ",
    "language": "ja",
    "isHint": False,
    "isSeriousStop": False,
    "isStopRequest": False,
    "stopTarget": "unknown",
    "matchedNgTopicId": None,
}


def test_valid_reply() -> None:
    output = parse_json_output(json.dumps(REPLY, ensure_ascii=False), ReplyOutput)
    assert output.text == "やあ"
    assert output.is_hint is False
    assert output.stop_target == "unknown"
    assert output.matched_ng_topic_id is None


def test_fenced_json_is_accepted() -> None:
    text = "```json\n" + json.dumps(REPLY) + "\n```"
    assert parse_json_output(text, ReplyOutput).language == "ja"


def test_valid_check_and_init() -> None:
    check = parse_json_output(
        '{"passed": false, "kind": ["badExample", "ngTopic"], "matchedIds": ["B-L-0001"],'
        ' "reason": "r"}',
        CheckOutput,
    )
    assert check.kind == ["badExample", "ngTopic"]
    init = parse_json_output(
        '{"items": [{"situation": "s", "category": "c", "aim": "a"}]}', InitOutput
    )
    assert init.items[0].category == "c"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "これはJSONではない",
        '{"text": "やあ"',  # 途中で切れた
        "前置き " + json.dumps(REPLY),  # JSON の前に文章
    ],
)
def test_broken_json_is_generation_failure(text: str) -> None:
    with pytest.raises(GenerationOutputError):
        parse_json_output(text, ReplyOutput)


@pytest.mark.parametrize(
    "change",
    [
        {"isHint": None},  # 型が違う
        {"stopTarget": "other"},  # 決めた値にない
        {"language": "japanese"},  # 2文字の言語コードでない
        {"extra": 1},  # 余計な項目
    ],
)
def test_wrong_shape_is_generation_failure(change: dict[str, Any]) -> None:
    with pytest.raises(GenerationOutputError):
        parse_json_output(json.dumps({**REPLY, **change}), ReplyOutput)


def test_missing_field_is_generation_failure() -> None:
    data = {k: v for k, v in REPLY.items() if k != "isStopRequest"}
    with pytest.raises(GenerationOutputError):
        parse_json_output(json.dumps(data), ReplyOutput)


def test_top_level_must_be_object() -> None:
    with pytest.raises(GenerationOutputError):
        parse_json_output("[]", ReplyOutput)
