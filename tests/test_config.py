import pytest

from danskhjaelp.config import Settings

REQUIRED = {
    "telegram_bot_token": "1:x",
    "telegram_webhook_secret": "s",
    "telegram_allowed_user_id": 1,
    "database_url": "postgresql+psycopg://u:p@h/db",
    "anthropic_api_key": "k",
}


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (
            "postgresql://o:p@ep-x.neon.tech/db?sslmode=require",
            "postgresql+psycopg://o:p@ep-x.neon.tech/db?sslmode=require",
        ),
        ("postgres://o:p@h/db", "postgresql+psycopg://o:p@h/db"),
        ("postgresql+psycopg://o:p@h/db", "postgresql+psycopg://o:p@h/db"),
        ("placeholder", "placeholder"),
    ],
)
def test_admin_url_gets_the_psycopg_driver(given: str, expected: str) -> None:
    settings = Settings(_env_file=None, database_admin_url=given, **REQUIRED)  # type: ignore[arg-type, call-arg]
    assert settings.database_admin_url == expected
