"""check・learn の途中経過(`private/check_progress.json`、`private/learn_progress.json`)。

開始時のデータの控え(ハッシュ)を持ち、再開時に変わっていたら知らせる。
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from barubot.storage.paths import repo_root

CHECK_PROGRESS = "check_progress.json"
LEARN_PROGRESS = "learn_progress.json"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


Verdict = Literal["ok", "ng"]


class CheckedPost(_Model):
    text: str
    summary_attached: bool
    verdict: Verdict | None = None
    reason: str = ""


class CheckedReply(_Model):
    post_index: int
    partner_text: str
    reply_text: str
    ending: str
    judgments: str  # 画面に出す AI の判定(表示だけ)
    verdict: Verdict | None = None
    reason: str = ""


class CheckProgress(_Model):
    data_hash: str
    posts: list[CheckedPost] = Field(default_factory=list)
    skipped: int = 0
    replies: list[CheckedReply] = Field(default_factory=list)


class LearnItem(_Model):
    situation: str
    category: str
    aim: str
    reply_text: str | None = None  # ばるぼっとの回答(見せる前に作って残す)


class LearnProgress(_Model):
    data_hash: str
    done: int = 0
    pending: list[LearnItem] = Field(default_factory=list)


def _path(name: str, root: Path | None) -> Path:
    return (repo_root() if root is None else root) / "private" / name


def load_progress[T: _Model](model: type[T], name: str, root: Path | None = None) -> T | None:
    path = _path(name, root)
    if not path.exists():
        return None
    return model.model_validate_json(path.read_text(encoding="utf-8"))


def save_progress(progress: _Model, name: str, root: Path | None = None) -> None:
    path = _path(name, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(progress.model_dump_json(by_alias=True, indent=2) + "\n", encoding="utf-8")


def clear_progress(name: str, root: Path | None = None) -> None:
    _path(name, root).unlink(missing_ok=True)
