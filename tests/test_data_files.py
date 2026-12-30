import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from barubot.storage.data_files import (
    load_aizuchi,
    load_answers,
    load_apology,
    load_ng_common,
    load_ng_topics,
    load_rules,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

Loader = Callable[[Path | None], list[Any]]

AT = "2026-12-30T22:20:00+09:00"
ANSWER: dict[str, Any] = {
    "id": "Q-0001",
    "situation": "状況",
    "answer": "",
    "isNg": False,
    "source": "init",
    "answeredAt": AT,
    "memo": "",
    "category": "分類",
}
NG_TOPIC: dict[str, Any] = {
    "id": "NG-0001",
    "topic": "話題",
    "description": "",
    "behavior": {"type": "none", "text": None},
    "source": "manual",
    "addedAt": AT,
    "memo": "",
    "enabled": True,
}
RULE: dict[str, Any] = {
    "id": "R-0001",
    "rule": "決まり",
    "description": "",
    "source": "x",
    "addedAt": AT,
    "memo": "",
    "enabled": True,
}
FIXED_TEXT: dict[str, Any] = {"text": "文面", "addedAt": AT, "memo": "", "enabled": True}

FILES: list[tuple[Loader, str, dict[str, Any]]] = [
    (load_answers, "answers.json", ANSWER),
    (load_ng_topics, "ng_topics.json", NG_TOPIC),
    (load_rules, "rules.json", RULE),
    (load_aizuchi, "aizuchi.json", {"id": "A-0001", **FIXED_TEXT}),
    (load_ng_common, "ng_common.json", {"id": "C-0001", **FIXED_TEXT}),
    (load_apology, "apology.json", {"id": "S-0001", **FIXED_TEXT}),
]


def _write(root: Path, name: str, content: str) -> None:
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / name).write_text(content, encoding="utf-8")


def _write_items(root: Path, name: str, *items: dict[str, Any]) -> None:
    _write(root, name, json.dumps(items, ensure_ascii=False))


@pytest.mark.parametrize("loader", [file[0] for file in FILES])
def test_repo_files_are_empty(loader: Loader) -> None:
    assert loader(REPO_ROOT) == []


@pytest.mark.parametrize(("loader", "name", "item"), FILES)
def test_valid_data(loader: Loader, name: str, item: dict[str, Any], tmp_path: Path) -> None:
    _write_items(tmp_path, name, item)

    [record] = loader(tmp_path)

    assert record.id == item["id"]


def test_camel_case_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_items(tmp_path, "answers.json", ANSWER)
    monkeypatch.setenv("BARUBOT_ROOT", str(tmp_path))

    [answer] = load_answers()

    assert answer.is_ng is False
    assert answer.answered_at.isoformat() == AT


@pytest.mark.parametrize(
    ("loader", "name", "item", "new_id"),
    [
        (load_answers, "answers.json", ANSWER, "Q-X-0001"),
        (load_ng_topics, "ng_topics.json", NG_TOPIC, "NG-X-0001"),
        (load_rules, "rules.json", RULE, "R-X-0001"),
    ],
)
def test_auto_added_id(
    loader: Loader, name: str, item: dict[str, Any], new_id: str, tmp_path: Path
) -> None:
    _write_items(tmp_path, name, {**item, "id": new_id})

    [record] = loader(tmp_path)

    assert record.id == new_id


@pytest.mark.parametrize(("loader", "name", "item"), FILES)
def test_wrong_id(loader: Loader, name: str, item: dict[str, Any], tmp_path: Path) -> None:
    _write_items(tmp_path, name, {**item, "id": "Z-0001"})

    with pytest.raises(ValueError, match=rf"{name}.*Z-0001"):
        loader(tmp_path)


@pytest.mark.parametrize(("loader", "name", "item"), FILES)
def test_duplicate_id(loader: Loader, name: str, item: dict[str, Any], tmp_path: Path) -> None:
    _write_items(tmp_path, name, item, item)

    with pytest.raises(ValueError, match=rf"{name}.*{item['id']}"):
        loader(tmp_path)


@pytest.mark.parametrize(
    ("loader", "name", "item"),
    [
        (load_answers, "answers.json", {**ANSWER, "answeredAt": "2026-12-30T22:20:00"}),
        (load_answers, "answers.json", {**ANSWER, "unknown": 1}),
        (
            load_ng_topics,
            "ng_topics.json",
            {**NG_TOPIC, "behavior": {"type": "none", "text": "文"}},
        ),
        (
            load_ng_topics,
            "ng_topics.json",
            {**NG_TOPIC, "behavior": {"type": "instruction", "text": None}},
        ),
    ],
)
def test_invalid_item(loader: Loader, name: str, item: dict[str, Any], tmp_path: Path) -> None:
    _write_items(tmp_path, name, item)

    with pytest.raises(ValueError, match=rf"{name}.*{item['id']}"):
        loader(tmp_path)


def test_broken_json(tmp_path: Path) -> None:
    _write(tmp_path, "answers.json", "[")

    with pytest.raises(json.JSONDecodeError):
        load_answers(tmp_path)


def test_not_an_array(tmp_path: Path) -> None:
    _write(tmp_path, "answers.json", "{}")

    with pytest.raises(ValueError, match=r"answers\.json"):
        load_answers(tmp_path)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_answers(tmp_path)
