import logging

import pytest

from danskhjaelp.observability import ErrorLog, configure_logging, redact


def test_redacts_telegram_token_in_urls() -> None:
    url = "POST https://api.telegram.org/bot123456:AAH-x_y9/getMe"
    assert redact(url) == "POST https://api.telegram.org/bot<redacted>/getMe"


def test_redacts_password_in_connection_strings() -> None:
    url = "postgresql://neondb_owner:s3cr3t@ep-x.neon.tech/db?sslmode=require"
    assert redact(url) == "postgresql://neondb_owner:<redacted>@ep-x.neon.tech/db?sslmode=require"


def test_httpx_no_longer_logs_request_urls() -> None:
    configure_logging()
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING


def test_report_tags_every_line_with_one_ref(caplog: pytest.LogCaptureFixture) -> None:
    errors = ErrorLog()
    try:
        raise ValueError("bad\nsecond line")
    except ValueError as error:
        report = errors.report(error, "lookup")
    assert len(report.ref) == 6
    assert report.summary == "ValueError: bad"
    assert errors.last is report
    assert caplog.messages[0] == f"ref={report.ref} in=lookup ValueError: bad"
    assert all(message.startswith(f"ref={report.ref}") for message in caplog.messages)
    assert any("Traceback" in message for message in caplog.messages)
