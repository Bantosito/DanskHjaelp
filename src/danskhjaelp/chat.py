"""What every handler shares: the services, replying in HTML, and error refs."""

from sqlalchemy.ext.asyncio import async_sessionmaker
from telegram import InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from danskhjaelp.dictionary import Dictionary
from danskhjaelp.observability import ErrorLog, ErrorReport

UNAVAILABLE = "Jeg kunne ikke slå det op lige nu. Prøv igen om lidt."
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

Context = ContextTypes.DEFAULT_TYPE


class Services:
    def __init__(
        self,
        sessions: async_sessionmaker,  # type: ignore[type-arg]
        dictionary: Dictionary,
        errors: ErrorLog | None = None,
        version: str = "dev",
        migrations_head: str | None = None,
    ) -> None:
        self.sessions = sessions
        self.dictionary = dictionary
        self.errors = errors or ErrorLog()
        self.version = version
        self.migrations_head = migrations_head


def services(context: Context) -> Services:
    found: Services = context.application.bot_data["services"]
    return found


async def reply(
    update: Update, text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> None:
    chat = update.effective_chat
    if chat:
        await chat.send_message(
            text,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW,
            reply_markup=reply_markup,
        )


def with_ref(text: str, report: ErrorReport) -> str:
    return f"{text} (ref <code>{report.ref}</code>)"
