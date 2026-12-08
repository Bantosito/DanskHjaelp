import logging
import time
from html import escape

import anthropic
from sqlalchemy import text as sql
from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    TypeHandler,
    filters,
)
from telegram.request import BaseRequest

from danskhjaelp import lesson, lookup, quiz
from danskhjaelp.cards import card_buttons, render_card
from danskhjaelp.chat import UNAVAILABLE, Context, Services, reply, services, with_ref
from danskhjaelp.dictionary import DictionaryError
from danskhjaelp.observability import redact

log = logging.getLogger(__name__)

__all__ = ["GREETING", "Services", "build_bot"]

GREETING = (
    "Hej! Jeg er DanskHjælp. Send mig et ord, så forklarer jeg det og gemmer det til dig.\n\n"
    'Tip: send ordet med sætningen, du så det i, fx: stort — "Det var et stort problem"\n\n'
    "📸 Efter en lektion: send et foto af din ordliste, "
    "eller indsæt listen med ét ord pr. linje.\n\n"
    "🎯 /quiz: øv de ord, du har gemt."
)
FAILED = "⚠️ Noget gik galt."
TOO_LONG = "Det er lidt langt. Send ét ord eller udtryk ad gangen (længere tekster kommer senere)."


async def start(update: Update, context: Context) -> None:
    await reply(update, GREETING)


async def status(update: Update, context: Context) -> None:
    """One message that says what works: database, migrations, model, version, last error."""
    found = services(context)
    lines = [f"<b>DanskHjælp</b> {escape(found.version[:7])}"]

    try:
        async with found.sessions() as session:
            current = await session.scalar(sql("SELECT version_num FROM alembic_version"))
        lines.append("✅ Database")
        if found.migrations_head is None or current == found.migrations_head:
            lines.append(f"✅ Migrations: {escape(str(current))}")
        else:
            lines.append(
                f"❌ Migrations: {escape(str(current))}, expected {escape(found.migrations_head)}"
            )
    except Exception as error:
        lines.append(f"❌ Database: <code>{escape(summarize(error))}</code>")

    try:
        model = await found.dictionary.check()
        lines.append(f"✅ Claude: {escape(model)}")
    except Exception as error:
        lines.append(f"❌ Claude: <code>{escape(summarize(error))}</code>")

    last = found.errors.last
    if last is None:
        lines.append("Last error: none since start")
    else:
        lines.append(
            f"Last error {last.at:%H:%M} UTC, ref <code>{last.ref}</code> "
            f"in {escape(last.where)}:\n<code>{escape(last.summary)}</code>"
        )
    await reply(update, "\n".join(lines))


def summarize(error: BaseException) -> str:
    return redact(f"{type(error).__name__}: {error}".splitlines()[0])[:200]


async def on_text(update: Update, context: Context) -> None:
    message = update.message
    if not message or not message.text:
        return
    user_data = context.user_data if context.user_data is not None else {}
    writing = user_data.pop(lesson.WRITE_KEY, None)
    if writing is not None:
        await lesson.on_written(update, context, *writing)
        return
    if await quiz.on_typed(update, context):
        return
    if lesson.is_list(message.text):
        await lesson.start(update, context, text=message.text)
        return
    fixing = user_data.pop("fixing", None)
    found = services(context)
    await message.chat.send_action(ChatAction.TYPING)
    started = time.monotonic()
    try:
        async with found.sessions() as session:
            if fixing is not None:
                corrected = await lookup.correct(session, found.dictionary, fixing, message.text)
                if corrected is None:
                    return
                item, note, accepted = corrected
                await reply(update, ("✅ " if accepted else "🤔 ") + note)
                if accepted:
                    await reply(update, render_card(item, 1), reply_markup=card_buttons(item))
                return
            if len(message.text) > lookup.MAX_LOOKUP_LENGTH:
                await reply(update, TOO_LONG)
                return
            log.info("lookup query=%r", message.text[:80])
            result = await lookup.look_up(session, found.dictionary, message.text)
    except (DictionaryError, anthropic.APIError) as error:
        await reply(update, with_ref(UNAVAILABLE, found.errors.report(error, "lookup")))
        return
    log.info(
        "lookup ok lemma=%r source=%s %.1fs",
        result.item.lemma,
        "database" if result.from_database else "claude",
        time.monotonic() - started,
    )
    await reply(
        update,
        render_card(result.item, result.times_looked_up),
        reply_markup=card_buttons(result.item),
    )


async def on_button(update: Update, context: Context) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()
    action, _, raw_id = query.data.partition(":")
    item_id = int(raw_id)
    found = services(context)

    if action == "fix":
        if context.user_data is not None:
            context.user_data["fixing"] = item_id
        await reply(
            update, "Skriv, hvad der er forkert, fx: <i>det hedder et bord, ikke en bord</i>"
        )
        return

    async with found.sessions() as session:
        if action == "ignore":
            item = await lookup.set_status(session, item_id, "ignoreret")
            if item:
                await reply(update, f"Ok, jeg spørger dig ikke om <b>{escape(item.lemma)}</b>.")
            return
        if action == "en":
            if query.message:
                await query.message.chat.send_action(ChatAction.TYPING)
            try:
                explained = await lookup.english_explanation(session, found.dictionary, item_id)
            except (DictionaryError, anthropic.APIError) as error:
                report = found.errors.report(error, "english")
                await reply(update, with_ref(UNAVAILABLE, report))
                return
            if explained:
                item, text = explained
                await reply(update, f"🇬🇧 <b>{escape(item.lemma)}</b>\n{escape(text)}")


def build_bot(
    token: str,
    allowed_user_id: int,
    services_: Services,
    request: BaseRequest | None = None,
) -> Application:  # type: ignore[type-arg]
    """Build the bot without a poller, because Telegram delivers updates by webhook."""
    builder = Application.builder().token(token).updater(None)
    if request is not None:
        builder = builder.request(request)
    bot = builder.build()
    bot.bot_data["services"] = services_

    async def only_me(update: Update, context: Context) -> None:
        # Anyone can message a Telegram bot, so everyone except me is stopped here.
        user = update.effective_user
        if user is None or user.id != allowed_user_id:
            raise ApplicationHandlerStop

    async def on_error(update: object, context: Context) -> None:
        """Anything a handler didn't catch: log it with a ref and tell me, never stay silent."""
        if context.error is None:
            return
        where = "button" if isinstance(update, Update) and update.callback_query else "message"
        report = services(context).errors.report(context.error, where)
        try:
            await context.bot.send_message(
                allowed_user_id,
                with_ref(FAILED, report) + f"\n<code>{escape(report.summary)}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception as error:
            log.error("ref=%s could not send the error message: %s", report.ref, redact(str(error)))

    bot.add_handler(TypeHandler(Update, only_me), group=-1)
    bot.add_handler(CommandHandler("start", start))
    bot.add_handler(CommandHandler("status", status))
    bot.add_handler(CommandHandler("quiz", quiz.command))
    bot.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    bot.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, lesson.on_photo))
    bot.add_handler(CallbackQueryHandler(lesson.on_button, pattern=r"^les:"))
    bot.add_handler(CallbackQueryHandler(quiz.on_button, pattern=r"^q:"))
    bot.add_handler(CallbackQueryHandler(on_button, pattern=r"^(en|fix|ignore):"))
    bot.add_error_handler(on_error)
    return bot
