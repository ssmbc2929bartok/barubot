"""init の途中経過(`private/init_progress.json`)。

まだ答えていない出題と、分類の一覧が確定済みかだけを持つ。答えた分は `data/answers.json` にある。
"""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from barubot.storage.paths import repo_root

PROGRESS_FILE = "init_progress.json"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


class PendingSituation(_Model):
    situation: str = Field(min_length=1)
    category: str = Field(min_length=1)
    aim: str


class InitProgress(_Model):
    categories_confirmed: bool = False
    pending: list[PendingSituation] = Field(default_factory=list)


def _path(root: Path | None) -> Path:
    return (repo_root() if root is None else root) / "private" / PROGRESS_FILE


def load_init_progress(root: Path | None = None) -> InitProgress:
    path = _path(root)
    if not path.exists():
        return InitProgress()
    return InitProgress.model_validate_json(path.read_text(encoding="utf-8"))


def save_init_progress(progress: InitProgress, root: Path | None = None) -> None:
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = progress.model_dump_json(by_alias=True, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


def clear_init_progress(root: Path | None = None) -> None:
    _path(root).unlink(missing_ok=True)
