"""GitHub への自動コミットの偽物。結果の列(None=成功か例外)を仕込める。"""

from dataclasses import dataclass, field

from barubot.storage.data_files import NgTopic, Rule


@dataclass
class FakeAutoCommitter:
    errors: list[Exception | None] = field(default_factory=list)
    committed: list[NgTopic | Rule] = field(default_factory=list)

    def append_ng_topic(self, topic: NgTopic) -> None:
        self._commit(topic)

    def append_rule(self, rule: Rule) -> None:
        self._commit(rule)

    def _commit(self, record: NgTopic | Rule) -> None:
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        self.committed.append(record)
