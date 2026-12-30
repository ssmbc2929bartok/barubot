"""poster サービス:Cloud Scheduler から呼ばれる3つの入口(雑談投稿、最新ポスト、ブログ)。

成功は 204、失敗は 500(Cloud Scheduler の再試行に乗る)。本文は返さない。
"""

import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Response, status

from barubot.pipelines.auto_add import commit_pending
from barubot.pipelines.blog_chunks import add_new_blog_articles
from barubot.pipelines.latest_posts import fetch_latest_posts
from barubot.pipelines.posting import run_post
from barubot.webhook import parts
from barubot.webhook.auth import verify_google_oidc

logger = logging.getLogger(__name__)
app = FastAPI()
OIDC = [Depends(verify_google_oidc)]


def _ok() -> Response:
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _failed() -> Response:
    return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)


@app.post("/jobs/post", dependencies=OIDC)
def post_job(
    schedule_time: Annotated[str | None, Header(alias="X-CloudScheduler-ScheduleTime")] = None,
) -> Response:
    """雑談投稿。予定時刻のヘッダーがなければ(手で呼んだとき)呼ばれた時刻を印にする。"""
    try:
        deps = parts.make_poster_parts().post
        outcome = run_post(deps, schedule_time or deps.now().isoformat())
    except Exception:
        logger.exception("雑談投稿に失敗した")
        return _failed()
    logger.info("雑談投稿のジョブ: %s", outcome)
    return _ok()


@app.post("/jobs/fetch-posts", dependencies=OIDC)
def fetch_posts_job() -> Response:
    """本アカウントの最新ポストの取得(停止中も動く)。"""
    try:
        fetch_latest_posts(parts.make_poster_parts().fetch)
    except Exception:
        logger.exception("最新ポストの取得に失敗した")
        return _failed()
    return _ok()


@app.post("/jobs/fetch-blog", dependencies=OIDC)
def fetch_blog_job() -> Response:
    """未コミットの自動追加のコミットし直しと、ブログの新しい記事の取り込み(停止中も動く)。"""
    try:
        p = parts.make_poster_parts()
        committed = commit_pending(p.store, p.committer)  # GitHub の失敗はジョブを失敗させない
        articles, chunks = add_new_blog_articles(p.blog, p.embedder, p.store)
    except Exception:
        logger.exception("ブログの取得に失敗した")
        return _failed()
    logger.info(
        "自動追加 %s 件をコミットし直し、新しい記事 %s 件(断片 %s 件)を足した",
        len(committed),
        articles,
        chunks,
    )
    return _ok()
