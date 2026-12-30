"""replier サービス:`/tasks/reply`。Cloud Tasks から返信1件を受けて処理する。"""

import logging

from fastapi import Depends, FastAPI, Request, Response, status
from pydantic import ValidationError

from barubot.pipelines.replying import handle_reply
from barubot.storage.tasks import ReplyTask
from barubot.webhook import parts
from barubot.webhook.auth import verify_google_oidc

logger = logging.getLogger(__name__)
app = FastAPI()


@app.post("/tasks/reply", dependencies=[Depends(verify_google_oidc)])
async def reply_task(request: Request) -> Response:
    """成功(返信した・諦めた・ためた)は 204、失敗は 500(Cloud Tasks の再試行に乗る)。"""
    try:
        task = ReplyTask.model_validate_json(await request.body())
    except ValidationError as error:
        logger.error("積まれた本文の形が違う: %s", error)
        return Response(status_code=status.HTTP_400_BAD_REQUEST)
    try:
        outcome = handle_reply(task, parts.make_replier_deps())
    except Exception:
        logger.exception("返信 %s に失敗した(再試行に任せる)", task.post_id)
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)
    logger.info("返信 %s を処理した: %s", task.post_id, outcome)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
