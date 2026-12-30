"""`data/*.json` の読み込みと検証。"""

import json
import re
from collections.abc import Iterable, Sequence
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


def parse_records[T: _Entry](
    model: type[T], name: str, text: str, id_pattern: str | None = None
) -> list[T]:
    """JSON の文字列を読んで検証する。`name` はエラーのメッセージに出すファイル名。"""
    items = json.loads(text)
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


def _path(name: str, root: Path | None) -> Path:
    base = repo_root() if root is None else root
    return base / "data" / name


def _load[T: _Entry](
    model: type[T], name: str, root: Path | None, id_pattern: str | None = None
) -> list[T]:
    text = _path(name, root).read_text(encoding="utf-8")
    return parse_records(model, name, text, id_pattern)


def load_answers(root: Path | None = None) -> list[Answer]:
    return _load(Answer, ANSWERS_FILE, root)


def load_ng_topics(root: Path | None = None) -> list[NgTopic]:
    return _load(NgTopic, NG_TOPICS_FILE, root)


def load_rules(root: Path | None = None) -> list[Rule]:
    return _load(Rule, RULES_FILE, root)


def load_aizuchi(root: Path | None = None) -> list[FixedText]:
    return _load(FixedText, "aizuchi.json", root, r"A-\d{4}")


def load_ng_common(root: Path | None = None) -> list[FixedText]:
    return _load(FixedText, "ng_common.json", root, r"C-\d{4}")


def load_apology(root: Path | None = None) -> list[FixedText]:
    return _load(FixedText, "apology.json", root, r"S-\d{4}")


# --- 分類の一覧(data/categories.json。T04) ---

CATEGORIES_FILE = "categories.json"


class Category(_Record):
    name: NonEmptyStr
    added_at: AwareDatetime


def parse_categories(name: str, text: str) -> list[Category]:
    """分類の一覧を読んで検証する。名前の重複はエラー。"""
    items = json.loads(text)
    if not isinstance(items, list):
        raise ValueError(f"{name}: 一番外側が配列ではない")
    categories: list[Category] = []
    seen: set[str] = set()
    for item in items:
        try:
            category = Category.model_validate(item)
        except ValidationError as error:
            raise ValueError(f"{name}: {item!r} の形が違う: {error}") from error
        if category.name in seen:
            raise ValueError(f"{name}: name={category.name!r} が重複している")
        seen.add(category.name)
        categories.append(category)
    return categories


def load_categories(root: Path | None = None) -> list[Category]:
    text = _path(CATEGORIES_FILE, root).read_text(encoding="utf-8")
    return parse_categories(CATEGORIES_FILE, text)


def append_categories(new: Sequence[Category], root: Path | None = None) -> None:
    """末尾に足す。すでにある名前、または足すものの中での重複は ValueError。"""
    categories = [*load_categories(root), *new]
    names = [category.name for category in categories]
    duplicated = sorted({name for name in names if names.count(name) > 1})
    if duplicated:
        raise ValueError(f"{CATEGORIES_FILE}: {', '.join(duplicated)} はもうある")
    items = [category.model_dump(mode="json", by_alias=True) for category in categories]
    text = json.dumps(items, ensure_ascii=False, indent=2) + "\n"
    _path(CATEGORIES_FILE, root).write_text(text, encoding="utf-8")


# --- 回答集の件数(本番に出す前の条件。FR-05) ---

REQUIRED_ANSWERS = 300  # init で集める件数(NG を含む)


def count_init_answers(answers: Sequence[Answer]) -> int:
    """init で答えた件数(NG を含む)。"""
    return sum(1 for answer in answers if answer.source == "init")


def answers_ready(root: Path | None = None) -> bool:
    """init の300件がそろっているか(T08・T09・T10 の確かめに使う)。"""
    return count_init_answers(load_answers(root)) >= REQUIRED_ANSWERS


# --- 書き込み ---

ANSWERS_FILE = "answers.json"
NG_TOPICS_FILE = "ng_topics.json"
RULES_FILE = "rules.json"


def dumps_records(records: Sequence[_Entry]) -> str:
    """`data/*.json` の書き方にする(2スペースの字下げ、ensure_ascii=False、末尾に改行)。

    キーは camelCase で、順番はモデルの項目の順。日時は ISO 8601(タイムゾーンつき)。
    """
    items = [record.model_dump(mode="json", by_alias=True) for record in records]
    return json.dumps(items, ensure_ascii=False, indent=2) + "\n"


def append_record[T: _Entry](records: list[T], record: T, name: str) -> list[T]:
    """読んだ並びの末尾に1件足した新しい並びを返す。ID が重複していたら ValueError。"""
    if any(existing.id == record.id for existing in records):
        raise ValueError(f"{name}: id={record.id!r} はもうある")
    return [*records, record]


def _append[T: _Entry](model: type[T], name: str, record: T, root: Path | None) -> None:
    records = append_record(_load(model, name, root), record, name)
    _path(name, root).write_text(dumps_records(records), encoding="utf-8")


def append_answer(answer: Answer, root: Path | None = None) -> None:
    _append(Answer, ANSWERS_FILE, answer, root)


def append_ng_topic(topic: NgTopic, root: Path | None = None) -> None:
    _append(NgTopic, NG_TOPICS_FILE, topic, root)


def append_rule(rule: Rule, root: Path | None = None) -> None:
    _append(Rule, RULES_FILE, rule, root)


def next_id(prefix: str, ids: Iterable[str]) -> str:
    """接頭辞ごとの次の連番(4桁のゼロ埋め)。`Q-` と `Q-X-` は別の連番として数える。

    例:`next_id("Q-", ["Q-0001", "Q-X-0005"])` は `Q-0002`。
    """
    pattern = re.compile(re.escape(prefix) + r"(\d{4})")
    numbers = [int(m.group(1)) for i in ids if (m := pattern.fullmatch(i))]
    number = max(numbers, default=0) + 1
    if number > 9999:
        raise ValueError(f"{prefix} の連番が 9999 を超える")
    return f"{prefix}{number:04d}"
