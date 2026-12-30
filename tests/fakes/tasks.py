"""Cloud Tasks の偽物。積んだものを記録する。同じ `task_id` は1つしか積まない(本物と同じ)。"""

from dataclasses import dataclass, field

from barubot.storage.tasks import ReplyTask


@dataclass
class FakeTaskQueue:
    errors: list[Exception | None] = field(default_factory=list)
    enqueued: list[tuple[ReplyTask, str | None]] = field(default_factory=list)

    def enqueue_reply(self, task: ReplyTask, task_id: str | None = None) -> None:
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        if task_id is not None and any(existing == task_id for _, existing in self.enqueued):
            return
        self.enqueued.append((task, task_id))
