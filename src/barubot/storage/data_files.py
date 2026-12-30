"""`data/*.json` の読み込みと検証。"""

import json
import re
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from pydantic.alias_generators import to_camel

from barubot.storage.paths import repo_root

NonEmptyStr = Annotated[str, Field(min_length=1)]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


class _Entry(_Record):
    id: str


class Answer(_Entry):
    id: Annotated[str, Field(pattern=r"^Q-(X-)?\d{4}$")]
    situation: NonEmptyStr
    answer: str
    is_ng: bool
    source: Literal["init", "learn"]
    answered_at: AwareDatetime
    memo: str
    category: NonEmptyStr


class Behavior(_Record):
    type: Literal["instruction", "fixed", "none"]
    text: str | None

    @model_validator(mode="after")
    def _check_text(self) -> Self:
        if self.type == "none":
            if self.text is not None:
                raise ValueError("type が none のとき text は null にする")
        elif not self.text:
            raise ValueError(f"type が {self.type} のとき text は空でない文字列にする")
        return self


class NgTopic(_Entry):
    id: Annotated[str, Field(pattern=r"^NG-(X-)?\d{4}$")]
    topic: NonEmptyStr
    description: str
    behavior: Behavior
    source: Literal["manual", "init", "x"]
    added_at: AwareDatetime
    memo: str
    enabled: bool


class Rule(_Entry):
    id: Annotated[str, Field(pattern=r"^R-(X-)?\d{4}$")]
    rule: NonEmptyStr
    description: str
    source: Literal["manual", "x"]
    added_at: AwareDatetime
    memo: str
    enabled: bool


class FixedText(_Entry):
    text: NonEmptyStr
    added_at: AwareDatetime
    memo: str
    enabled: bool


def _load[T: _Entry](
    model: type[T], name: str, root: Path | None, id_pattern: str | None = None
) -> list[T]:
    base = repo_root() if root is None else root
    items = json.loads((base / "data" / name).read_text(encoding="utf-8"))
    if not isinstance(items, list):
        raise ValueError(f"{name}: 一番外側が配列ではない")

    records: list[T] = []
    seen: set[str] = set()
    for item in items:
        item_id = item.get("id") if isinstance(item, dict) else None
        try:
            record = model.model_validate(item)
        except ValidationError as error:
            raise ValueError(f"{name}: id={item_id!r} の形が違う: {error}") from error
        if id_pattern is not None and not re.fullmatch(id_pattern, record.id):
            raise ValueError(f"{name}: id={record.id!r} の形が違う")
        if record.id in seen:
            raise ValueError(f"{name}: id={record.id!r} が重複している")
        seen.add(record.id)
        records.append(record)
    return records


def load_answers(root: Path | None = None) -> list[Answer]:
    return _load(Answer, "answers.json", root)


def load_ng_topics(root: Path | None = None) -> list[NgTopic]:
    return _load(NgTopic, "ng_topics.json", root)


def load_rules(root: Path | None = None) -> list[Rule]:
    return _load(Rule, "rules.json", root)


def load_aizuchi(root: Path | None = None) -> list[FixedText]:
    return _load(FixedText, "aizuchi.json", root, r"A-\d{4}")


def load_ng_common(root: Path | None = None) -> list[FixedText]:
    return _load(FixedText, "ng_common.json", root, r"C-\d{4}")


def load_apology(root: Path | None = None) -> list[FixedText]:
    return _load(FixedText, "apology.json", root, r"S-\d{4}")
