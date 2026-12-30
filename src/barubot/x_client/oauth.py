"""`barubot x-login` の認可(OAuth 2.0 の Authorization Code + PKCE。設計書 v1.1)。"""

import base64
import hashlib
import secrets
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from barubot.x_client.auth import TOKEN_URL
from barubot.x_client.errors import XApiError

AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
SCOPES = ("tweet.read", "tweet.write", "users.read", "offline.access")


@dataclass(frozen=True)
class Pkce:
    verifier: str
    challenge: str  # S256


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_in: int  # 秒


def make_pkce() -> Pkce:
    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return Pkce(verifier, challenge)


def make_state() -> str:
    return secrets.token_urlsafe(32)


def authorize_url(client_id: str, redirect_uri: str, state: str, pkce: Pkce) -> str:
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(SCOPES),
        "state": state,
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


def exchange_code(
    http: httpx.Client,
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    pkce: Pkce,
) -> Tokens:
    """認可コードをトークンに換える(Basic 認証。トークンの更新と同じ形)。"""
    try:
        response = http.post(
            TOKEN_URL,
            auth=(client_id, client_secret),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": pkce.verifier,
            },
        )
    except httpx.HTTPError as error:
        raise XApiError(f"X のトークンの発行を呼べなかった: {error}") from error
    if response.is_error:
        raise XApiError(
            f"X のトークンの発行が {response.status_code} で失敗した", response.status_code
        )
    try:
        body = response.json()
        return Tokens(
            str(body["access_token"]), str(body["refresh_token"]), int(body["expires_in"])
        )
    except (ValueError, KeyError, TypeError) as error:
        raise XApiError(f"X のトークンの応答の形が違う: {error}") from error
