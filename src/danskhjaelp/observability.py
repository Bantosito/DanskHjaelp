"""Logging that is readable in Azure and never contains secrets, plus a record of the last error."""

import logging
import re
import secrets
import traceback
from dataclasses import dataclass
from datetime import UTC, datetime

# Telegram puts the bot token in every request URL: https://api.telegram.org/bot<token>/getMe
_BOT_TOKEN = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
# Connection strings: keep the scheme and host, drop the password.
_URL_PASSWORD = re.compile(r"(://[^:/@\s]+:)[^@\s]+@")
# Azure's probes and the smoke test hit these every few seconds.
_NOISY_PATHS = ('"GET /healthz', '"GET /readyz')

log = logging.getLogger("danskhjaelp")


def redact(text: str) -> str:
    text = _BOT_TOKEN.sub("bot<redacted>", text)
    return _URL_PASSWORD.sub(r"\1<redacted>@", text)


class _Redact(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        return True


class _DropProbes(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not any(path in record.getMessage() for path in _NOISY_PATHS)


class _Handler(logging.StreamHandler):  # type: ignore[type-arg]
    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        self.addFilter(_Redact())


def configure_logging() -> None:
    """One line per event, at INFO, with secrets removed. Azure adds the timestamp."""
    root = logging.getLogger()
    if not any(isinstance(h, _Handler) for h in root.handlers):
        root.addHandler(_Handler())
    root.setLevel(logging.INFO)
    # httpx logs every request URL at INFO, which includes the Telegram bot token.
    for noisy in ("httpx", "httpcore", "telegram.ext.ExtBot"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _DropProbes) for f in access.filters):
        access.addFilter(_DropProbes())


@dataclass
class ErrorReport:
    ref: str
    where: str
    summary: str
    at: datetime


class ErrorLog:
    """Remembers the last error, for /status. Per replica, and lost when it scales to zero."""

    def __init__(self) -> None:
        self.last: ErrorReport | None = None

    def report(self, error: BaseException, where: str) -> ErrorReport:
        """Log the error once, tagged with a short ref that the user also sees."""
        ref = secrets.token_hex(3)
        summary = redact(f"{type(error).__name__}: {error}".splitlines()[0])[:300]
        log.error("ref=%s in=%s %s", ref, where, summary)
        # Every traceback line carries the ref, so searching for it finds the whole trace.
        for line in "".join(traceback.format_exception(error)).splitlines():
            log.error("ref=%s | %s", ref, line)
        self.last = ErrorReport(ref, where, summary, datetime.now(UTC))
        return self.last
