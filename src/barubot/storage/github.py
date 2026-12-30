"""GitHub への自動コミット(本番中に追加したNG話題・決まりごと)。

Contents API で対象ファイルを読み、1件追記して main に直接コミットする。
"""

import base64
from typing import Protocol

import httpx

from barubot.storage.data_files import (
    NG_TOPICS_FILE,
    RULES_FILE,
    NgTopic,
    Rule,
    append_record,
    dumps_records,
    parse_records,
)

API_BASE = "https://api.github.com"
BRANCH = "main"
NG_TOPICS_PATH = f"data/{NG_TOPICS_FILE}"
RULES_PATH = f"data/{RULES_FILE}"


class GitHubCommitError(Exception):
    """自動コミットに失敗した(呼び出し側は `committed` を偽のまま残す)。"""


class AutoCommitter(Protocol):
    def append_ng_topic(self, topic: NgTopic) -> None:
        """`data/ng_topics.json` に1件追記してコミットする。失敗は GitHubCommitError。"""
        ...

    def append_rule(self, rule: Rule) -> None:
        """`data/rules.json` に1件追記してコミットする。失敗は GitHubCommitError。"""
        ...


class GitHubCommitter:
    def __init__(self, token: str, repository: str, http: httpx.Client | None = None) -> None:
        self._repository = repository
        self._http = http or httpx.Client(timeout=30)
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def append_ng_topic(self, topic: NgTopic) -> None:
        self._commit(NG_TOPICS_PATH, topic)

    def append_rule(self, rule: Rule) -> None:
        self._commit(RULES_PATH, rule)

    def _url(self, path: str) -> str:
        return f"{API_BASE}/repos/{self._repository}/contents/{path}"

    def _commit(self, path: str, record: NgTopic | Rule) -> None:
        # ファイルが途中で変わっていた(sha の不一致)ときは、読み直して1回だけやり直す
        for attempt in range(2):
            try:
                if self._try_commit(path, record):
                    return
            except httpx.HTTPError as error:
                raise GitHubCommitError(f"{path}: {error}") from error
            if attempt == 1:
                raise GitHubCommitError(f"{path}: sha が合わず、やり直しても通らなかった")

    def _try_commit(self, path: str, record: NgTopic | Rule) -> bool:
        """コミットできたら(またはもう入っていたら)真、sha の不一致なら偽。"""
        response = self._http.get(self._url(path), params={"ref": BRANCH}, headers=self._headers)
        self._raise_for_status(path, response)
        body = response.json()
        text = base64.b64decode(body["content"]).decode("utf-8")

        new_text: str
        if isinstance(record, NgTopic):
            topics = parse_records(NgTopic, path, text)
            if any(t.id == record.id for t in topics):
                return True  # 前回のコミットが通っていた(印をつけ損ねた)ときは、二重に足さない
            new_text = dumps_records(append_record(topics, record, path))
        else:
            rules = parse_records(Rule, path, text)
            if any(r.id == record.id for r in rules):
                return True
            new_text = dumps_records(append_record(rules, record, path))

        put = self._http.put(
            self._url(path),
            headers=self._headers,
            json={
                "message": f"auto: {record.id} を追加",
                "content": base64.b64encode(new_text.encode("utf-8")).decode("ascii"),
                "sha": body["sha"],
                "branch": BRANCH,
            },
        )
        if put.status_code == httpx.codes.CONFLICT:
            return False
        self._raise_for_status(path, put)
        return True

    @staticmethod
    def _raise_for_status(path: str, response: httpx.Response) -> None:
        if response.is_error:
            raise GitHubCommitError(f"{path}: GitHub が {response.status_code} を返した")
