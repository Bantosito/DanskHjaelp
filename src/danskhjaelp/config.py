from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration from the environment. In Azure the secrets come from Key Vault."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    telegram_bot_token: str
    telegram_webhook_secret: str
    telegram_allowed_user_id: int
    database_url: str
    anthropic_api_key: str
    # Lookups are short and frequent, so low effort keeps them fast. Model and effort can be
    # changed per environment without a code change.
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    public_url: str | None = None
    # The git commit the image was built from, shown by /status.
    app_version: str = "dev"

    # Only set for the release job, which manages the database.
    database_admin_url: str | None = None
    app_db_role: str | None = None
    app_db_password: str | None = None

    @field_validator("database_admin_url")
    @classmethod
    def use_psycopg_driver(cls, url: str | None) -> str | None:
        """Accept the connection string as Neon shows it, which names no driver."""
        if url is None:
            return None
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url.removeprefix(prefix)
        return url
