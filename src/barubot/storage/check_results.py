"""ローカル検査の回ごとの結果の要約(非公開バケットの `checks/[4桁の連番].json`)。"""

import json
import re
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from barubot.storage.bucket import BucketStore

CHECKS_PREFIX = "checks/"
_NAME = re.compile(r"^checks/(\d{4})\.json$")


class CheckSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    checked_at: AwareDatetime
    post_count: Annotated[int, Field(ge=0)]
    post_ng: Annotated[int, Field(ge=0)]
    reply_count: Annotated[int, Field(ge=0)]
    reply_ng: Annotated[int, Field(ge=0)]
    skipped: Annotated[
        int, Field(ge=0)
    ]  # 作り直しを使い切って投稿しなかったポスト(200件に数えない)
    ng_bad_example_ids: list[str]
    passed: bool


def _numbers(bucket: BucketStore) -> list[int]:
    return sorted(int(m.group(1)) for p in bucket.list(CHECKS_PREFIX) if (m := _NAME.match(p)))


def write_check_summary(bucket: BucketStore, summary: CheckSummary) -> str:
    """次の連番で書き、そのパスを返す。"""
    number = max(_numbers(bucket), default=0) + 1
    path = f"{CHECKS_PREFIX}{number:04d}.json"
    text = json.dumps(summary.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2)
    bucket.write_text(path, text + "\n")
    return path


def latest_check_summary(bucket: BucketStore) -> CheckSummary | None:
    """いちばん新しい回(なければ None)。T10 の deploy の確かめにも使う。"""
    numbers = _numbers(bucket)
    if not numbers:
        return None
    text = bucket.read_text(f"{CHECKS_PREFIX}{numbers[-1]:04d}.json")
    return CheckSummary.model_validate_json(text)
