"""Cloud Tasks への積み込み(receiver と `barubot resume` が使う)。"""

from typing import Annotated, Protocol

from google.cloud import tasks_v2
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

REPLY_PATH = "/tasks/reply"


class ReplyTask(BaseModel):
    """Cloud Tasks に積む本文(設計書 4. の8項目)。"""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    post_id: Annotated[str, Field(min_length=1)]
    text: str
    author_id: Annotated[str, Field(min_length=1)]
    author_username: str
    author_display_name: str
    conversation_id: str
    in_reply_to_post_id: str | None
    received_at: AwareDatetime

    def to_json_bytes(self) -> bytes:
        return self.model_dump_json(by_alias=True).encode("utf-8")


class TaskQueue(Protocol):
    def enqueue_reply(self, task: ReplyTask, task_id: str | None = None) -> None:
        """返信1件を積む。`task_id` を渡すとタスク名にする(同じ名前は1つしか積まれない)。"""
        ...


def build_reply_task_request(
    task: ReplyTask,
    *,
    queue_path: str,
    replier_url: str,
    invoker_sa: str,
    task_id: str | None = None,
) -> tasks_v2.CreateTaskRequest:
    """積むときの要求を組み立てる。宛先は replier の `/tasks/reply`、OIDC トークンつき。"""
    http_request = tasks_v2.HttpRequest(
        http_method=tasks_v2.HttpMethod.POST,
        url=replier_url.rstrip("/") + REPLY_PATH,
        headers={"Content-Type": "application/json"},
        body=task.to_json_bytes(),
        oidc_token=tasks_v2.OidcToken(service_account_email=invoker_sa),
    )
    cloud_task = tasks_v2.Task(http_request=http_request)
    if task_id is not None:
        cloud_task.name = f"{queue_path}/tasks/{task_id}"
    return tasks_v2.CreateTaskRequest(parent=queue_path, task=cloud_task)


class CloudTasksQueue:
    def __init__(
        self,
        client: tasks_v2.CloudTasksClient,
        *,
        project_id: str,
        region: str,
        queue: str,
        replier_url: str,
        invoker_sa: str,
    ) -> None:
        self._client = client
        self._queue_path = client.queue_path(project_id, region, queue)
        self._replier_url = replier_url
        self._invoker_sa = invoker_sa

    def enqueue_reply(self, task: ReplyTask, task_id: str | None = None) -> None:
        request = build_reply_task_request(
            task,
            queue_path=self._queue_path,
            replier_url=self._replier_url,
            invoker_sa=self._invoker_sa,
            task_id=task_id,
        )
        self._client.create_task(request=request)
