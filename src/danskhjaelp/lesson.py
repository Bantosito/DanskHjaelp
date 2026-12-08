"""Lesson import: a photo of my word list (or a pasted list) becomes saved words.

The bot reads the page, asks only about lines it isn't sure of, offers tips where my own meaning
looks off, then looks everything up and tags it with the lesson. Every question is one tap, and
"trust your guesses" skips them all.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from html import escape
from typing import Any

import anthropic
from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from danskhjaelp import lookup
from danskhjaelp.chat import UNAVAILABLE, reply, services, with_ref
from danskhjaelp.db import Chunk, Document, Item, ItemSource
from danskhjaelp.dictionary import DictionaryError, ImageType, PageReading
from danskhjaelp.observability import ErrorLog

Context = ContextTypes.DEFAULT_TYPE
Send = Callable[[str, InlineKeyboardMarkup | None], Awaitable[Any]]

MIN_LIST_LINES = 3
# The API takes images up to 5 MB. Telegram's own photo compression stays well below that.
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_TYPES: dict[str, ImageType] = {
    "image/jpeg": "image/jpeg",
    "image/png": "image/png",
    "image/gif": "image/gif",
    "image/webp": "image/webp",
}
MONTHS = ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]
WRITE_KEY = "lesson_write"


def is_list(text: str) -> bool:
    """Three or more lines is a word list. Two lines stay a word plus the sentence it came from."""
    return sum(1 for line in text.splitlines() if line.strip()) >= MIN_LIST_LINES


def lesson_title(now: datetime) -> str:
    return f"Lektion {now.day}. {MONTHS[now.month - 1]}"


def unsure(lines: list[dict[str, Any]]) -> list[int]:
    """Lines still waiting for me: not sure, and not yet picked, written or skipped."""
    return [i for i, line in enumerate(lines) if not line["sure"] and line["choice"] is None]


def with_tips(lines: list[dict[str, Any]]) -> list[int]:
    return [i for i, line in enumerate(lines) if line["tip"] and line["choice"] != ""]


def button(text: str, document_id: int, *parts: object) -> InlineKeyboardButton:
    data = ":".join(["les", str(document_id), *map(str, parts)])
    return InlineKeyboardButton(text, callback_data=data)


def overview(document: Document) -> tuple[str, InlineKeyboardMarkup]:
    lines = document.lines or []
    waiting = len(unsure(lines))
    text = (
        f"📸 <b>{escape(document.source or '')}</b>: jeg læste {len(lines)} linjer.\n"
        f"✅ {len(lines) - waiting} er tydelige · 🤔 {waiting} skal lige tjekkes"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                button(f"👀 Tjek {waiting}", document.id, "check"),
                button("✨ Brug dine gæt", document.id, "trust"),
            ]
        ]
    )
    return text, markup


def question(document: Document, index: int) -> tuple[str, InlineKeyboardMarkup]:
    lines = document.lines or []
    line = lines[index]
    total = sum(1 for each in lines if not each["sure"])
    number = total - len(unsure(lines)) + 1
    meaning = f', "{escape(line["meaning"])}"' if line["meaning"] else ""
    text = (
        f"🤔 {number}/{total}: linje {index + 1}{meaning}\n"
        f"Det ligner: <i>{escape(line['written'])}</i>"
    )
    options = [
        button(option, document.id, "pick", index, n)
        for n, option in enumerate(line["options"][:3] or [line["danish"]])
    ]
    rest = [
        button("✏️ Skriv", document.id, "write", index),
        button("⏭ Spring over", document.id, "skip", index),
    ]
    return text, InlineKeyboardMarkup([options, rest])


def tips(document: Document) -> tuple[str, InlineKeyboardMarkup]:
    lines = document.lines or []
    found = with_tips(lines)
    bullets = "\n".join(f"• {escape(lines[i]['tip'])}" for i in found)
    text = f"💡 {len(found)} tips om dine noter\n{bullets}"
    markup = InlineKeyboardMarkup(
        [
            [
                button("👍 Brug tipsene", document.id, "tips", 1),
                button("Behold mine", document.id, "tips", 0),
            ]
        ]
    )
    return text, markup


def summary(document: Document, result: lookup.ImportResult) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"🎉 <b>{escape(document.source or '')}</b> er gemt!\n"
        f"{len(result.words)} ord · {result.new} nye · {result.known} havde du i forvejen"
    )
    doubtful = [word.item.lemma for word in result.words if word.new and word.item.uncertain]
    if doubtful:
        text += f"\n⚠️ Tjek i ordbogen: {escape(', '.join(doubtful))}"
    if result.failed:
        text += f"\n❌ Kunne ikke slås op: {escape(', '.join(result.failed))}"
    row = [button("📋 Se listen", document.id, "list")]
    if result.words:
        row.append(InlineKeyboardButton("🎯 Øv lektionen", callback_data=f"q:lesson:{document.id}"))
    return text, InlineKeyboardMarkup([row])


async def start(
    update: Update,
    context: Context,
    *,
    image: bytes | None = None,
    image_type: ImageType = "image/jpeg",
    text: str = "",
) -> None:
    """Read the page, save it as a lesson and ask about the unclear lines."""
    message = update.effective_message
    if message is None:
        return
    found = services(context)
    await message.chat.send_action(ChatAction.TYPING)
    try:
        reading = await found.dictionary.read_page(image=image, image_type=image_type, text=text)
    except (DictionaryError, anthropic.APIError) as error:
        await reply(update, with_ref(UNAVAILABLE, found.errors.report(error, "read page")))
        return
    if not reading.lines:
        await reply(update, "Jeg kunne ikke finde nogen danske ord her. Prøv et skarpere billede.")
        return

    async with found.sessions() as session:
        document = await save_reading(session, reading, "photo" if image else "list")
        await session.commit()

    async def send(text: str, markup: InlineKeyboardMarkup | None) -> None:
        await reply(update, text, reply_markup=markup)

    if unsure(document.lines or []):
        await send(*overview(document))
    else:
        await next_step(document.id, context, send)


async def save_reading(session: Any, reading: PageReading, kind: str) -> Document:
    lines = [{**line.model_dump(), "choice": None} for line in reading.lines]
    document = Document(
        type="lesson",
        source=lesson_title(datetime.now(UTC)),
        tags=["lesson", kind],
        status="checking",
        lines=lines,
    )
    session.add(document)
    await session.flush()
    transcript = "\n".join(
        line.written + (f" – {line.meaning}" if line.meaning else "") for line in reading.lines
    )
    session.add(Chunk(document_id=document.id, page=1, text=transcript))
    return document


async def next_step(document_id: int, context: Context, send: Send) -> None:
    """Whatever comes next: the next unclear line, the tips, or the import itself."""
    found = services(context)
    async with found.sessions() as session:
        document = await session.get(Document, document_id)
    if document is None or document.status != "checking":
        await send("Den lektion er allerede gemt.", None)
        return
    lines = document.lines or []
    waiting = unsure(lines)
    if waiting:
        await send(*question(document, waiting[0]))
    elif with_tips(lines) and not any(line.get("tips_seen") for line in lines):
        await send(*tips(document))
    else:
        await finish(document_id, context, send)


async def finish(document_id: int, context: Context, send: Send) -> None:
    found = services(context)
    async with found.sessions() as session:
        document = await session.get(Document, document_id, with_for_update=True)
        # Telegram can deliver the same tap twice; only the first one imports.
        if document is None or document.status != "checking":
            return
        document.status = "importing"
        await session.commit()
    lines = [
        (line["choice"] or line["danish"], line["meaning"])
        for line in document.lines or []
        if line["choice"] != ""
    ]
    await send(f"⏳ Slår {len(lines)} ord op …", None)
    errors: ErrorLog = found.errors
    result = await lookup.import_lines(
        found.sessions,
        found.dictionary,
        document_id,
        lines,
        on_error=lambda error, where: errors.report(error, where),
    )
    async with found.sessions() as session:
        saved = await session.get(Document, document_id)
        if saved is not None:
            saved.status = "done"
            await session.commit()
    await send(*summary(document, result))


async def update_lines(
    context: Context, document_id: int, change: Callable[[list[dict[str, Any]]], None]
) -> bool:
    """Apply a change to the lesson's lines while it's still being checked."""
    async with services(context).sessions() as session:
        document = await session.get(Document, document_id, with_for_update=True)
        if document is None or document.status != "checking" or document.lines is None:
            return False
        lines = [dict(line) for line in document.lines]
        change(lines)
        document.lines = lines
        await session.commit()
    return True


async def on_button(update: Update, context: Context) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()
    _, raw_id, action, *args = query.data.split(":")
    document_id = int(raw_id)

    async def edit(text: str, markup: InlineKeyboardMarkup | None) -> None:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)

    def choose(index: int, value: str) -> Callable[[list[dict[str, Any]]], None]:
        def change(lines: list[dict[str, Any]]) -> None:
            lines[index]["choice"] = value

        return change

    if action == "trust":

        def trust(lines: list[dict[str, Any]]) -> None:
            for line in lines:
                if line["choice"] is None:
                    line["choice"] = line["danish"]

        await update_lines(context, document_id, trust)
    elif action == "pick":
        index, option = int(args[0]), int(args[1])

        def pick(lines: list[dict[str, Any]]) -> None:
            options = lines[index]["options"] or [lines[index]["danish"]]
            lines[index]["choice"] = options[option]

        await update_lines(context, document_id, pick)
    elif action == "skip":
        await update_lines(context, document_id, choose(int(args[0]), ""))
    elif action == "write":
        if context.user_data is not None:
            context.user_data[WRITE_KEY] = (document_id, int(args[0]))
        await edit("✏️ Skriv ordet, som det skal være:", None)
        return
    elif action == "tips":
        use = args[0] == "1"

        def apply_tips(lines: list[dict[str, Any]]) -> None:
            for line in lines:
                line["tips_seen"] = True
                if use and line["tip"] and line["better_meaning"]:
                    line["meaning"] = line["better_meaning"]

        await update_lines(context, document_id, apply_tips)
    elif action == "list":
        await edit(*await word_list(context, document_id))
        return
    await next_step(document_id, context, edit)


async def on_written(update: Update, context: Context, document_id: int, index: int) -> None:
    """My answer after tapping ✏️ Skriv."""
    message = update.effective_message
    if message is None or not message.text:
        return
    word = " ".join(message.text.split())

    def change(lines: list[dict[str, Any]]) -> None:
        lines[index]["choice"] = word

    await update_lines(context, document_id, change)

    async def send(text: str, markup: InlineKeyboardMarkup | None) -> None:
        await reply(update, text, reply_markup=markup)

    await next_step(document_id, context, send)


async def word_list(context: Context, document_id: int) -> tuple[str, InlineKeyboardMarkup | None]:
    async with services(context).sessions() as session:
        document = await session.get(Document, document_id)
        rows = (
            await session.execute(
                select(Item, ItemSource.note)
                .join(ItemSource, ItemSource.item_id == Item.id)
                .where(ItemSource.document_id == document_id)
                .order_by(ItemSource.id)
            )
        ).all()
    title = escape(document.source or "") if document else ""
    entries = "\n".join(
        f"<b>{escape(item.lemma)}</b> – {escape(item.meaning_en)}"
        + (f" <i>({escape(note)})</i>" if note else "")
        for item, note in rows
    )
    return f"📋 <b>{title}</b>\n{entries}", None


async def on_photo(update: Update, context: Context) -> None:
    """A photo, or an image sent as a file: read it as a lesson page."""
    message = update.effective_message
    if message is None:
        return
    image_type: ImageType = "image/jpeg"
    if message.photo:
        file = await message.photo[-1].get_file()
    elif message.document and message.document.mime_type in IMAGE_TYPES:
        if (message.document.file_size or 0) > MAX_IMAGE_BYTES:
            await reply(update, "Billedet er for stort. Send det som et almindeligt foto i stedet.")
            return
        image_type = IMAGE_TYPES[message.document.mime_type]
        file = await message.document.get_file()
    else:
        await reply(update, "Jeg kan læse JPEG-, PNG- og WebP-billeder. Send siden som et foto.")
        return
    image = bytes(await file.download_as_bytearray())
    await start(update, context, image=image, image_type=image_type)
