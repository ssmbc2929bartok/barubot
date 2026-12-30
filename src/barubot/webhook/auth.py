"""Cloud Tasks・Cloud Scheduler からの呼び出しを、Google の OIDC トークンで確かめる(設計書 4.)。

T07(summarizer)のほか、T08・T09 もこの依存関数を使う。
"""

import logging
from typing import Annotated, Any

from fastapi import Header, HTTPException, status
from google.auth.exceptions import GoogleAuthError
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from barubot.storage.settings import load_settings

logger = logging.getLogger(__name__)
_BEARER = "bearer "


def _reject(reason: str) -> HTTPException:
    logger.warning("呼び出し元を確かめられなかったので断った: %s", reason)
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN)


def verify_google_oidc(authorization: Annotated[str | None, Header()] = None) -> None:
    """`Authorization: Bearer [トークン]` を確かめる。合わなければ 403。

    audience は `BARUBOT_AUDIENCE`(そのサービス自身の URL)、トークンの `email` は
    `BARUBOT_INVOKER_SA` と一致し、`email_verified` が真であること。
    """
    if authorization is None or not authorization.lower().startswith(_BEARER):
        raise _reject("Authorization: Bearer がない")
    token = authorization[len(_BEARER) :].strip()
    if not token:
        raise _reject("トークンが空")
    settings = load_settings()
    if not settings.barubot_audience or not settings.barubot_invoker_sa:
        raise _reject("BARUBOT_AUDIENCE か BARUBOT_INVOKER_SA が設定されていない")
    try:
        claims: dict[str, Any] = id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
            token, google_requests.Request(), audience=settings.barubot_audience
        )
    except (ValueError, GoogleAuthError) as error:
        raise _reject(f"トークンが正しくない: {error}") from error
    if claims.get("email") != settings.barubot_invoker_sa:
        raise _reject(f"email が違う: {claims.get('email')}")
    if claims.get("email_verified") is not True:
        raise _reject("email_verified が真でない")
