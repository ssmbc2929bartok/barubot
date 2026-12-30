"""本番の返信1件(replier の中身。FR-02、FR-07、FR-08、FR-12、CR-07、CR-09)。

HTTP は知らない。失敗は例外のまま上げ、replier が失敗(500)にして Cloud Tasks の再試行に任せる。
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from barubot.pipelines.auto_add import AutoAddRequest, AutoAddStore, auto_add
from barubot.pipelines.generation_data import Summary
from barubot.pipelines.generation_flows import (
    GenerationDeps,
    ReplyResult,
    create_apology,
    create_reply,
)
from barubot.pipelines.x_flags import call_x, clear_credit_flag
from barubot.storage.firestore_models import (
    BlockedUser,
    PendingMention,
    ReplyLog,
    RuntimeSettings,
    StoppedConversation,
    XUsageKind,
)
from barubot.storage.firestore_models import ReplyResult as LogResult
from barubot.storage.github import AutoCommitter
from barubot.storage.tasks import ReplyTask
from barubot.x_client.client import XClient, XPost
from barubot.x_client.errors import (
    XApiError,
    XPermanentError,
)

logger = logging.getLogger(__name__)

Outcome = Literal[
    "alreadyDone",  # replied・gaveUp の記録があった
    "alreadyPosting",  # 投稿直前の印があるやり直し(返信しない)
    "pending",  # 停止中なのでためた
    "blockedUser",  # 停止を求めた相手
    "stoppedConversation",  # 本気の制止のあとの会話
    "stopRequest",  # 今回、停止を求められた
    "replied",
    "apologized",  # 本気の制止に謝罪した
    "gaveUp",  # X が 400・403・404 を返した
]

BOT = "ばるぼっと"
MAIN = "本人"
OTHER = "ほかの人"


class ReplyStore(AutoAddStore, Protocol):
    def get_reply_log(self, post_id: str) -> ReplyLog | None: ...

    def create_reply_log(self, post_id: str, now: datetime) -> ReplyLog: ...

    def update_reply_result(
        self, post_id: str, result: LogResult, reply_post_id: str | None = None
    ) -> None: ...

    def set_pending_mention(self, post_id: str, mention: PendingMention) -> None: ...

    def delete_pending_mention(self, post_id: str) -> None: ...

    def get_blocked_user(self, user_id: str) -> BlockedUser | None: ...

    def set_blocked_user(self, user_id: str, user: BlockedUser) -> None: ...

    def get_stopped_conversation(self, conversation_id: str) -> StoppedConversation | None: ...

    def set_stopped_conversation(self, conversation_id: str, item: StoppedConversation) -> None: ...

    def get_runtime(self) -> RuntimeSettings: ...

    def update_runtime(self, **fields: object) -> None: ...

    def increment_x_usage(self, kind: XUsageKind, now: datetime, count: int = 1) -> None: ...


@dataclass(frozen=True)
class ReplierDeps:
    store: ReplyStore
    x: XClient
    committer: AutoCommitter
    generation: Callable[[], GenerationDeps]  # 生成が要るときだけ組み立てる(データの読み込みが重い)
    summary: Callable[[], Summary | None]
    bot_user_id: str
    main_user_id: str
    now: Callable[[], datetime]


class _Run:
    def __init__(self, task: ReplyTask, deps: ReplierDeps) -> None:
        self.task = task
        self.deps = deps
        self.store = deps.store

    # --- X の呼び出し ---

    def get_post(self, post_id: str, *, tolerant: bool) -> XPost | None:
        """1件取る。消えている・見られないときは None。`tolerant` なら、どの失敗も None にする。"""
        try:
            post = call_x(self.store, lambda: self.deps.x.get_post(post_id))
        except XPermanentError:
            return None
        except XApiError as error:
            if not tolerant:
                raise
            logger.warning("ポスト %s を取り直せなかった(取れた分で進める): %s", post_id, error)
            return None
        if post is not None:
            self.store.increment_x_usage("reads", self.deps.now())
        return post

    # --- 記録 ---

    def finish(self, result: LogResult, reply_post_id: str | None = None) -> None:
        self.store.update_reply_result(self.task.post_id, result, reply_post_id)
        self.store.delete_pending_mention(self.task.post_id)  # 停止中にためた分の後始末

    def stopped(self) -> bool:
        """停止中ならためて真を返す(`replyLogs` は processing のまま)。"""
        if not self.store.get_runtime().stopped:
            return False
        task = self.task
        self.store.set_pending_mention(
            task.post_id,
            PendingMention(
                text=task.text,
                author_id=task.author_id,
                author_username=task.author_username,
                author_display_name=task.author_display_name,
                conversation_id=task.conversation_id,
                in_reply_to_post_id=task.in_reply_to_post_id,
                received_at=task.received_at,
            ),
        )
        logger.info("停止中なので %s をためた", task.post_id)
        return True

    def post_reply(self, text: str) -> Literal["pending", "gaveUp", "replied"]:
        """停止中を確かめ、投稿直前の印をつけて返信する。"""
        if self.stopped():
            return "pending"
        self.store.update_reply_result(self.task.post_id, "posting")
        try:
            reply_id = call_x(self.store, lambda: self.deps.x.reply(text, self.task.post_id))
        except XPermanentError as error:
            logger.warning("返信できない種類の失敗なので諦めた(%s): %s", self.task.post_id, error)
            self.finish("gaveUp")
            return "gaveUp"
        now = self.deps.now()
        self.store.increment_x_usage("replies", now)
        clear_credit_flag(self.store)
        self.finish("replied", reply_id)
        return "replied"

    # --- 流れ ---

    def run(self) -> Outcome:
        task, store = self.task, self.store
        log = store.get_reply_log(task.post_id)
        if log is not None and log.result in ("replied", "gaveUp"):
            return "alreadyDone"
        if log is not None and log.result == "posting":
            logger.warning("投稿直前の印があるやり直しなので返信しない: %s", task.post_id)
            return "alreadyPosting"
        if log is None:
            store.create_reply_log(task.post_id, self.deps.now())
        if self.stopped():
            return "pending"
        if store.get_blocked_user(task.author_id) is not None:
            self.finish("gaveUp")
            return "blockedUser"
        stopped_conversation = store.get_stopped_conversation(task.conversation_id)
        if (
            stopped_conversation is not None
            and stopped_conversation.trigger_post_id != task.post_id
        ):
            self.finish("gaveUp")
            return "stoppedConversation"

        target = None
        if task.in_reply_to_post_id:
            target = self.get_post(task.in_reply_to_post_id, tolerant=False)
        generation = self.deps.generation()
        result = create_reply(
            generation, task.text, target.text if target else None, self.deps.summary()
        )

        if result.is_stop_request:
            store.set_blocked_user(
                task.author_id,
                BlockedUser(
                    username=task.author_username,
                    trigger_post_id=task.post_id,
                    created_at=self.deps.now(),
                ),
            )
            logger.info("停止を求められたので、相手 %s を記録した", task.author_id)
            self.finish("gaveUp")
            return "stopRequest"
        if result.is_serious_stop and task.author_id == self.deps.main_user_id:
            return self.serious_stop(generation, result, target)
        outcome = self.post_reply(result.text)
        return outcome

    def serious_stop(
        self, generation: GenerationDeps, result: ReplyResult, target: XPost | None
    ) -> Outcome:
        """本アカウントの本気の制止:元の発言を取り直して自動追加し、謝罪して会話をやめる。"""
        task, deps = self.task, self.deps
        posts: list[XPost] = []  # 新しい順
        if target is not None:
            posts.append(target)
            # 確認(target)の返信先=匂わせ、その返信先=ばるぼっとの元の発言。2件まで
            parent_id = target.in_reply_to_post_id
            for _ in range(2):
                if not parent_id:
                    break
                parent = self.get_post(parent_id, tolerant=True)
                if parent is None:
                    break
                posts.append(parent)
                parent_id = parent.in_reply_to_post_id

        def who(author_id: str) -> str:
            if author_id == deps.bot_user_id:
                return BOT
            return MAIN if author_id == deps.main_user_id else OTHER

        conversation = [(who(p.author_id), p.text) for p in reversed(posts)]
        conversation.append((MAIN, task.text))
        names = [task.author_username, task.author_display_name]
        for post in posts:
            if post.author_id != deps.bot_user_id:
                names += [post.author_username or "", post.author_display_name or ""]
        auto_add(
            generation.generator,
            self.store,
            deps.committer,
            AutoAddRequest(
                trigger_post_id=task.post_id,
                conversation=conversation,
                stop_target=result.stop_target,
                participant_names=[n for n in names if n],
            ),
            deps.now(),
        )
        apology = create_apology(
            generation, task.text, target.text if target else None, result.language
        )
        self.store.set_stopped_conversation(
            task.conversation_id,
            StoppedConversation(trigger_post_id=task.post_id, created_at=deps.now()),
        )
        outcome = self.post_reply(apology.text)
        return "apologized" if outcome == "replied" else outcome


def handle_reply(task: ReplyTask, deps: ReplierDeps) -> Outcome:
    """返信1件を処理して、どう終わったかを返す。"""
    return _Run(task, deps).run()
