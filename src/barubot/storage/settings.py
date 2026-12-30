"""秘密情報と環境ごとの値。手元は `private/.env`、本番は環境変数(Secret Manager から注入)を読む。"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from barubot.storage.paths import repo_root


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", env_file_encoding="utf-8")

    # 値がない項目は None。使う部品の側で、要るものだけを取り出して渡す
    x_client_id: str | None = None
    x_client_secret: str | None = None  # Webhook の署名と CRC の鍵も兼ねる
    x_bearer_token: str | None = None  # Webhook の登録だけに使う(手元だけ)
    x_bot_user_id: str | None = None
    x_main_user_id: str | None = None
    x_main_username: str | None = None  # @なし
    anthropic_api_key: str | None = None
    anthropic_admin_api_key: str | None = None
    anthropic_api_key_id: str | None = None  # ばるぼっとの API キーの ID(apikey_…)。使用額を絞る
    voyage_api_key: str | None = None
    github_token: str | None = None
    github_repository: str | None = None
    gcp_project_id: str | None = None
    gcp_region: str = "asia-northeast1"
    barubot_bucket: str | None = None
    barubot_tasks_queue: str = "barubot-reply"
    barubot_replier_url: str | None = None
    barubot_invoker_sa: str | None = None
    barubot_audience: str | None = None  # Cloud Run のサービス自身の URL(OIDC の audience)


def load_settings(root: Path | None = None) -> Settings:
    """環境変数と `private/.env` から読む。両方にあれば環境変数を優先する。"""
    base = repo_root() if root is None else root
    env_file = base / "private" / ".env"
    return Settings(_env_file=env_file if env_file.exists() else None)
