"""AI に出させる JSON の形と、その検証。項目名は camelCase(設計書 3.)。"""

import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from barubot.generation.errors import GenerationOutputError

# 出力全体が ```json ... ``` で囲まれていたときだけ、囲みを外す
_FENCE = re.compile(r"\A\s*```(?:json)?\s*\n(?P<body>.*?)\n\s*```\s*\Z", re.DOTALL)


class AiOutput(BaseModel):
    """AI の出力の形の親。知らない項目があれば形が違うとみなす。"""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


class ReplyOutput(AiOutput):
    """返信を作る AI の出力(7項目)。"""

    text: str
    language: Annotated[str, Field(pattern=r"^[a-z]{2}$")]
    is_hint: bool
    is_serious_stop: bool
    is_stop_request: bool
    stop_target: Literal["ngTopic", "rule", "unknown"]
    matched_ng_topic_id: str | None


class TextOutput(AiOutput):
    """本文だけの出力(雑談投稿、呼ぶ回、謝罪、訳)。"""

    text: str


class CheckOutput(AiOutput):
    """検査する AI の出力。`kind` は引っかかった種類をすべて並べる。"""

    passed: bool
    kind: list[Literal["badExample", "ngTopic", "xRule"]]
    matched_ids: list[str]
    reason: str


class InitItem(AiOutput):
    situation: Annotated[str, Field(min_length=1)]
    category: Annotated[str, Field(min_length=1)]
    aim: str


class CategoriesOutput(AiOutput):
    """init の最初に作る分類の一覧。"""

    categories: Annotated[list[Annotated[str, Field(min_length=1)]], Field(min_length=1)]


class InitOutput(AiOutput):
    """init の出題(10件ずつ)。"""

    items: list[InitItem]


class AutoAddOutput(AiOutput):
    """本気の制止から自動追加する1件(T08)。"""

    target: Literal["ngTopic", "rule"]
    title: Annotated[str, Field(min_length=1)]
    description: str


class NameCheckOutput(AiOutput):
    """名前が入っていないかの確かめ(T08)。"""

    has_name: bool
    title: Annotated[str, Field(min_length=1)]
    description: str


def parse_json_output[T: AiOutput](text: str, model: type[T]) -> T:
    """AI の出力を JSON として読み、形を確かめる。形が違えば GenerationOutputError。"""
    match = _FENCE.match(text)
    body = match.group("body") if match else text
    try:
        data = json.loads(body)
    except json.JSONDecodeError as error:
        raise GenerationOutputError(f"JSON として読めない: {error}") from error
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise GenerationOutputError(f"JSON の形が違う: {error}") from error
