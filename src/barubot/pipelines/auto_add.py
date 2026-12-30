"""本気の制止からの自動追加(FR-07、CR-03、FR-14):要約、名前の伏せ字、autoAdded、自動コミット。"""

import dataclasses
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from barubot.generation.claude import TextGenerator
from barubot.generation.json_output import AutoAddOutput, NameCheckOutput, parse_json_output
from barubot.generation.prompt_files import load_prompt
from barubot.pipelines.generation_data import GenerationData
from barubot.storage.data_files import Behavior, NgTopic, Rule
from barubot.storage.firestore_models import AutoAdded, AutoAddedNgTopic, AutoAddedRule
from barubot.storage.github import AutoCommitter, GitHubCommitError

ANONYMOUS = "[匿名]"
AUTO_ADD_TOKENS = 2_000
NG_PREFIX = "NG-X-"
RULE_PREFIX = "R-X-"
MIN_NAME_LENGTH = 2  # 1文字の表示名で照合すると、ふつうの文字まで伏せてしまうため

logger = logging.getLogger(__name__)


class AutoAddStore(Protocol):
    def add_auto_added(self, prefix: str, build: Callable[[str], AutoAdded]) -> str: ...

    def list_auto_added(self) -> list[tuple[str, AutoAdded]]: ...

    def mark_auto_added_committed(self, item_id: str) -> None: ...


@dataclass(frozen=True)
class AutoAddRequest:
    trigger_post_id: str  # 本気の制止のポストID
    conversation: Sequence[tuple[str, str]]  # (誰の発言か, 本文) を古い順に。取れた分だけ
    stop_target: Literal["ngTopic", "rule", "unknown"]
    participant_names: Sequence[str]  # 会話の参加者の@名・表示名(照合で伏せる)


def anonymize(text: str, names: Sequence[str]) -> str:
    """参加者の@名・表示名を `[匿名]` に置き換える(大文字小文字は区別しない。長い名前から)。"""
    candidates = {name.strip().lstrip("@") for name in names}
    for name in sorted((n for n in candidates if len(n) >= MIN_NAME_LENGTH), key=len, reverse=True):
        text = re.sub(r"[@\uff20]?" + re.escape(name), ANONYMOUS, text, flags=re.IGNORECASE)
    return text


def memo_for(trigger_post_id: str) -> str:
    """自動追加の memo。同じ制止を、やり直しで二重に足さないための目印も兼ねる。"""
    return f"X の本気の制止(ポスト {trigger_post_id})から自動追加"


def _summarize(generator: TextGenerator, request: AutoAddRequest) -> AutoAddOutput:
    lines = "".join(f"{who}:{text}\n" for who, text in request.conversation)
    user = f"# 振り分けの見立て\n{request.stop_target}\n\n# 会話(古い順)\n{lines}"
    raw = generator.generate(load_prompt("auto_add"), user, AUTO_ADD_TOKENS)
    return parse_json_output(raw, AutoAddOutput)


def _check_names(generator: TextGenerator, title: str, description: str) -> tuple[str, str]:
    user = json.dumps({"title": title, "description": description}, ensure_ascii=False)
    raw = generator.generate(load_prompt("name_check"), user, AUTO_ADD_TOKENS)
    output = parse_json_output(raw, NameCheckOutput)
    if not output.has_name:
        return title, description
    logger.warning("自動追加の文に名前が残っていたので、AI に伏せさせた")
    return output.title, output.description


def auto_add(
    generator: TextGenerator,
    store: AutoAddStore,
    committer: AutoCommitter,
    request: AutoAddRequest,
    now: datetime,
) -> str:
    """要約して autoAdded に書き、未コミットの分とまとめてコミットする。追加した ID を返す。

    同じ制止の分がもうあれば(やり直し)、足さずにその ID を返す。AI の失敗は例外のまま上げる。
    """
    memo = memo_for(request.trigger_post_id)
    existing = next((i for i, item in store.list_auto_added() if item.memo == memo), None)
    if existing is not None:
        commit_pending(store, committer)
        return existing

    output = _summarize(generator, request)
    title = anonymize(output.title, request.participant_names)
    description = anonymize(output.description, request.participant_names)
    title, description = _check_names(generator, title, description)

    def build(item_id: str) -> AutoAdded:
        if output.target == "ngTopic":
            return AutoAddedNgTopic(
                topic=title,
                description=description,
                behavior=Behavior(type="none", text=None),
                source="x",
                added_at=now,
                memo=memo,
                enabled=True,
                committed=False,
            )
        return AutoAddedRule(
            rule=title,
            description=description,
            source="x",
            added_at=now,
            memo=memo,
            enabled=True,
            committed=False,
        )

    prefix = NG_PREFIX if output.target == "ngTopic" else RULE_PREFIX
    item_id = store.add_auto_added(prefix, build)
    logger.info("本気の制止から %s を自動追加した", item_id)
    commit_pending(store, committer)
    return item_id


def to_record(item_id: str, item: AutoAdded) -> NgTopic | Rule:
    fields = item.model_dump(exclude={"committed"})
    if isinstance(item, AutoAddedNgTopic):
        return NgTopic.model_validate({"id": item_id, **fields})
    return Rule.model_validate({"id": item_id, **fields})


def commit_pending(store: AutoAddStore, committer: AutoCommitter) -> list[str]:
    """`committed` が偽の分を ID 順にコミットし、通った ID を返す。

    失敗したら警告を出してそこで止め、その分と残りは偽のまま次回に回す(例外は上げない)。
    """
    done: list[str] = []
    for item_id, item in sorted(store.list_auto_added(), key=lambda pair: pair[0]):
        if item.committed:
            continue
        record = to_record(item_id, item)
        try:
            if isinstance(record, NgTopic):
                committer.append_ng_topic(record)
            else:
                committer.append_rule(record)
        except GitHubCommitError as error:
            logger.warning(
                "自動追加 %s をコミットできなかった(残りは次回に回す): %s", item_id, error
            )
            break
        store.mark_auto_added_committed(item_id)
        done.append(item_id)
    return done


def with_auto_added(data: GenerationData, items: Sequence[tuple[str, AutoAdded]]) -> GenerationData:
    """コンテナのファイルにまだ入っていない自動追加の分を、生成のデータに足す。"""
    known = {t.id for t in data.ng_topics} | {r.id for r in data.rules}
    records = [to_record(i, item) for i, item in items if i not in known]
    return dataclasses.replace(
        data,
        ng_topics=[*data.ng_topics, *(r for r in records if isinstance(r, NgTopic))],
        rules=[*data.rules, *(r for r in records if isinstance(r, Rule))],
    )
