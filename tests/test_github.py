import base64
import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from barubot.storage.data_files import Behavior, NgTopic, Rule, dumps_records
from barubot.storage.github import GitHubCommitError, GitHubCommitter

JST = timezone(timedelta(hours=9))
AT = datetime(2026, 12, 30, 22, 20, tzinfo=JST)
URL = "https://api.github.com/repos/owner/barubot/contents/data/ng_topics.json"


def _topic(topic_id: str) -> NgTopic:
    return NgTopic(
        id=topic_id,
        topic="話題",
        description="",
        behavior=Behavior(type="none", text=None),
        source="x" if "-X-" in topic_id else "manual",
        added_at=AT,
        memo="",
        enabled=True,
    )


def _content(records: list[NgTopic]) -> str:
    return base64.b64encode(dumps_records(records).encode("utf-8")).decode("ascii")


class FakeGitHub:
    """Contents API の偽物。GET の中身と、PUT の応答の列を仕込む。"""

    def __init__(self, files: list[list[NgTopic]], put_statuses: list[int]) -> None:
        self.files = files
        self.put_statuses = put_statuses
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "GET":
            records = self.files.pop(0) if len(self.files) > 1 else self.files[0]
            return httpx.Response(
                200, json={"content": _content(records), "sha": f"sha{len(self.requests)}"}
            )
        return httpx.Response(self.put_statuses.pop(0), json={})

    def committer(self) -> GitHubCommitter:
        http = httpx.Client(transport=httpx.MockTransport(self.handler))
        return GitHubCommitter("token", "owner/barubot", http=http)

    def puts(self) -> list[dict[str, object]]:
        return [json.loads(r.content) for r in self.requests if r.method == "PUT"]


def test_appends_one_record_and_commits_to_main() -> None:
    github = FakeGitHub(files=[[_topic("NG-0001")]], put_statuses=[200])
    github.committer().append_ng_topic(_topic("NG-X-0001"))

    get, put = github.requests
    assert str(get.url) == URL + "?ref=main"
    assert get.headers["Authorization"] == "Bearer token"
    assert str(put.url) == URL
    body = github.puts()[0]
    assert body["message"] == "auto: NG-X-0001 を追加"
    assert body["branch"] == "main"
    assert body["sha"] == "sha1"
    new_text = base64.b64decode(str(body["content"])).decode("utf-8")
    assert new_text == dumps_records([_topic("NG-0001"), _topic("NG-X-0001")])


def test_rule_goes_to_rules_json() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(
                200, json={"content": base64.b64encode(b"[]\n").decode(), "sha": "s"}
            )
        return httpx.Response(201, json={})

    committer = GitHubCommitter(
        "token", "owner/barubot", http=httpx.Client(transport=httpx.MockTransport(handler))
    )
    rule = Rule(
        id="R-X-0001", rule="決まり", description="", source="x", added_at=AT, memo="", enabled=True
    )
    committer.append_rule(rule)
    assert requests[1].url.path.endswith("/contents/data/rules.json")


def test_rereads_and_retries_once_on_sha_mismatch() -> None:
    changed = [_topic("NG-0001"), _topic("NG-0002")]
    github = FakeGitHub(files=[[_topic("NG-0001")], changed], put_statuses=[409, 200])
    github.committer().append_ng_topic(_topic("NG-X-0001"))

    assert [r.method for r in github.requests] == ["GET", "PUT", "GET", "PUT"]
    second = github.puts()[1]
    assert second["sha"] == "sha3"  # 読み直した sha を使う
    assert base64.b64decode(str(second["content"])).decode() == dumps_records(
        [*changed, _topic("NG-X-0001")]
    )


def test_gives_up_after_second_sha_mismatch() -> None:
    github = FakeGitHub(files=[[]], put_statuses=[409, 409])
    with pytest.raises(GitHubCommitError):
        github.committer().append_ng_topic(_topic("NG-X-0001"))
    assert [r.method for r in github.requests] == ["GET", "PUT", "GET", "PUT"]


def test_skips_when_record_is_already_in_file() -> None:
    github = FakeGitHub(files=[[_topic("NG-X-0001")]], put_statuses=[])
    github.committer().append_ng_topic(_topic("NG-X-0001"))
    assert [r.method for r in github.requests] == ["GET"]


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(500, json={}),
        lambda r: httpx.Response(401, json={}),
    ],
)
def test_http_errors_raise_commit_error(handler: Callable[[httpx.Request], httpx.Response]) -> None:
    committer = GitHubCommitter(
        "token", "owner/barubot", http=httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(GitHubCommitError):
        committer.append_ng_topic(_topic("NG-X-0001"))


def test_network_error_raises_commit_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("つながらない", request=request)

    committer = GitHubCommitter(
        "token", "owner/barubot", http=httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(GitHubCommitError):
        committer.append_ng_topic(_topic("NG-X-0001"))
