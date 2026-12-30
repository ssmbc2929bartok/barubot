import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from google.cloud import tasks_v2

from barubot.storage.tasks import CloudTasksQueue, ReplyTask, build_reply_task_request
from tests.fakes.tasks import FakeTaskQueue

JST = timezone(timedelta(hours=9))
QUEUE = "projects/p/locations/asia-northeast1/queues/barubot-reply"


def _task() -> ReplyTask:
    return ReplyTask(
        post_id="111",
        text="@barubot やあ",
        author_id="u1",
        author_username="someone",
        author_display_name="だれか",
        conversation_id="c1",
        in_reply_to_post_id=None,
        received_at=datetime(2026, 12, 30, 22, 20, tzinfo=JST),
    )


def test_request_goes_to_replier_with_oidc() -> None:
    request = build_reply_task_request(
        _task(),
        queue_path=QUEUE,
        replier_url="https://replier.example.run.app/",
        invoker_sa="invoker@p.iam.gserviceaccount.com",
    )
    http = request.task.http_request

    assert request.parent == QUEUE
    assert http.url == "https://replier.example.run.app/tasks/reply"
    assert http.http_method == tasks_v2.HttpMethod.POST
    assert http.headers["Content-Type"] == "application/json"
    assert http.oidc_token.service_account_email == "invoker@p.iam.gserviceaccount.com"
    assert request.task.name == ""  # 名前を渡さなければ Cloud Tasks が決める


def test_body_has_the_eight_fields_in_camel_case() -> None:
    request = build_reply_task_request(
        _task(), queue_path=QUEUE, replier_url="https://r", invoker_sa="sa"
    )
    body = json.loads(request.task.http_request.body)
    assert body == {
        "postId": "111",
        "text": "@barubot やあ",
        "authorId": "u1",
        "authorUsername": "someone",
        "authorDisplayName": "だれか",
        "conversationId": "c1",
        "inReplyToPostId": None,
        "receivedAt": "2026-12-30T22:20:00+09:00",
    }
    assert ReplyTask.model_validate_json(request.task.http_request.body) == _task()


def test_task_id_becomes_task_name() -> None:
    request = build_reply_task_request(
        _task(), queue_path=QUEUE, replier_url="https://r", invoker_sa="sa", task_id="reply-111"
    )
    assert request.task.name == f"{QUEUE}/tasks/reply-111"


def test_cloud_tasks_queue_calls_create_task() -> None:
    client = MagicMock(spec=tasks_v2.CloudTasksClient)
    client.queue_path.return_value = QUEUE
    queue = CloudTasksQueue(
        client,
        project_id="p",
        region="asia-northeast1",
        queue="barubot-reply",
        replier_url="https://r",
        invoker_sa="sa",
    )
    queue.enqueue_reply(_task())

    client.queue_path.assert_called_once_with("p", "asia-northeast1", "barubot-reply")
    request = client.create_task.call_args.kwargs["request"]
    assert request.task.http_request.url == "https://r/tasks/reply"


def test_fake_queue_keeps_one_task_per_id_and_can_fail() -> None:
    queue = FakeTaskQueue(errors=[RuntimeError("落ちた"), None])
    with pytest.raises(RuntimeError):
        queue.enqueue_reply(_task())
    queue.enqueue_reply(_task(), task_id="a")
    queue.enqueue_reply(_task(), task_id="a")
    assert len(queue.enqueued) == 1
