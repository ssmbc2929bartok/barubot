"""悪い例(CR-06)。非公開バケットの `bad_examples/bad_examples.json` に全件を入れる。

由来ごとに ID の接頭辞を分ける:自己学習は `B-L-0001`、ローカル検査は `B-C-0001`(設計書 3.)。
書き足すのは T06。T05 は検査のために読む。
"""

import json
from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter
from pydantic.alias_generators import to_camel

from barubot.storage.bucket import BucketStore

BAD_EXAMPLES_PATH = "bad_examples/bad_examples.json"


class BadExample(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    id: Annotated[str, Field(pattern=r"^B-[LC]-\d{4}$")]
    text: Annotated[str, Field(min_length=1)]  # ばるぼっとの発言
    context: str | None  # 返信なら相手の発言(自己学習ならシチュエーション)。ポストなら null
    reason: str  # なぜ NG か。本人が書いたときだけ(空でもよい)
    source: Literal["learn", "check"]
    added_at: AwareDatetime


_LIST = TypeAdapter(list[BadExample])


def load_bad_examples(bucket: BucketStore) -> list[BadExample]:
    """全件。ファイルがまだなければ空。ID の重複はエラー。"""
    try:
        text = bucket.read_text(BAD_EXAMPLES_PATH)
    except FileNotFoundError:
        return []
    examples = _LIST.validate_json(text)
    ids = [example.id for example in examples]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{BAD_EXAMPLES_PATH}: ID が重複している")
    return examples


def save_bad_examples(bucket: BucketStore, examples: Sequence[BadExample]) -> None:
    """ファイル全体を書き直す。"""
    items = [example.model_dump(mode="json", by_alias=True) for example in examples]
    bucket.write_text(BAD_EXAMPLES_PATH, json.dumps(items, ensure_ascii=False, indent=2) + "\n")
