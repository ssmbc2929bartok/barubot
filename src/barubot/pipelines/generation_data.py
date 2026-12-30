"""生成と検査で読むファイルの中身(設定文、data/*.json、悪い例)と、要約の扱い。"""

from dataclasses import dataclass, field
from pathlib import Path

from barubot.storage.bad_examples import BadExample, load_bad_examples
from barubot.storage.bucket import BucketStore
from barubot.storage.data_files import (
    Answer,
    FixedText,
    NgTopic,
    Rule,
    load_aizuchi,
    load_answers,
    load_apology,
    load_ng_common,
    load_ng_topics,
    load_rules,
)
from barubot.storage.persona import load_persona


@dataclass(frozen=True)
class GenerationData:
    persona: str
    answers: list[Answer] = field(default_factory=list)
    ng_topics: list[NgTopic] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    aizuchi: list[FixedText] = field(default_factory=list)
    ng_common: list[FixedText] = field(default_factory=list)
    apology: list[FixedText] = field(default_factory=list)
    bad_examples: list[BadExample] = field(default_factory=list)

    @property
    def enabled_ng_topics(self) -> list[NgTopic]:
        return [topic for topic in self.ng_topics if topic.enabled]

    @property
    def enabled_rules(self) -> list[Rule]:
        return [rule for rule in self.rules if rule.enabled]

    @property
    def usable_answers(self) -> list[Answer]:
        """口調の手本にできる回答(NG を除く)。"""
        return [answer for answer in self.answers if not answer.is_ng]


def load_generation_data(bucket: BucketStore, root: Path | None = None) -> GenerationData:
    return GenerationData(
        persona=load_persona(root),
        answers=load_answers(root),
        ng_topics=load_ng_topics(root),
        rules=load_rules(root),
        aizuchi=load_aizuchi(root),
        ng_common=load_ng_common(root),
        apology=load_apology(root),
        bad_examples=load_bad_examples(bucket),
    )


@dataclass(frozen=True)
class Summary:
    """話題の傾向の要約。`approved` は `settings/runtime` の `summaryApprovedAt` が入っているか。"""

    text: str
    approved: bool


def usable_summary(summary: Summary | None) -> str | None:
    """初回に本人が OK を出す前は使わない。"""
    if summary is None or not summary.approved or not summary.text.strip():
        return None
    return summary.text
