"""Quizzes: a short round of tasks from my saved words, scheduled with FSRS.

Every saved word gets a few cards (meaning, recall, gender, a gap in its example). /quiz asks the
cards that are due, one word at most once per round. Answers move each card's next date: a wrong
answer brings it back soon, a right one pushes it further out. No model calls, so quizzes are free.
"""

from datetime import UTC, datetime, timedelta
from html import escape
from typing import Any

from fsrs import Card as FsrsCard
from fsrs import Rating, Scheduler, State
from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode

from danskhjaelp import tasks
from danskhjaelp.chat import Context, reply, services
from danskhjaelp.db import Card, Document, Item, ItemSource, Quiz, Review

ROUND_SIZE = 8
NEW_PER_ROUND = 4
LESSON_SIZE = 10
# A text sent this long after a typed question is a new lookup, not an answer.
TYPED_WINDOW = timedelta(minutes=30)
# A card counts as known once FSRS expects me to remember it for three weeks.
KNOWN_AFTER_DAYS = 21
BUTTON_LENGTH = 40

SCHEDULER = Scheduler()
RATINGS = {"right": Rating.Good, "almost": Rating.Hard, "wrong": Rating.Again}
NOTHING_DUE = "🎉 Intet at øve lige nu."


def now() -> datetime:
    return datetime.now(UTC)


# --- Cards ----------------------------------------------------------------------------------


def new_card(item_id: int, kind: str, at: datetime) -> Card:
    fresh = FsrsCard(due=at)
    return Card(
        item_id=item_id,
        kind=kind,
        state=fresh.state.value,
        step=fresh.step,
        stability=fresh.stability,
        difficulty=fresh.difficulty,
        due=fresh.due,
        last_review=fresh.last_review,
    )


async def sync_cards(session: AsyncSession) -> None:
    """Give every word the cards it should have; drop cards a correction made impossible."""
    items = (await session.scalars(select(Item))).all()
    existing = {(card.item_id, card.kind): card for card in await session.scalars(select(Card))}
    wanted = {(item.id, kind) for item in items for kind in tasks.kinds_for(item)}
    at = now()
    for item_id, kind in wanted - existing.keys():
        session.add(new_card(item_id, kind, at))
    for key in existing.keys() - wanted:
        await session.delete(existing[key])
    await session.flush()


def schedule(card: Card, rating: Rating, at: datetime) -> None:
    current = FsrsCard(
        card_id=card.id,
        state=State(card.state),
        step=card.step,
        stability=card.stability,
        difficulty=card.difficulty,
        due=card.due,
        last_review=card.last_review,
    )
    updated, _ = SCHEDULER.review_card(current, rating, review_datetime=at)
    card.state = updated.state.value
    card.step = updated.step
    card.stability = updated.stability
    card.difficulty = updated.difficulty
    card.due = updated.due
    card.last_review = updated.last_review


def choose(cards: list[Card], size: int, new_limit: int) -> list[Card]:
    """Words I've seen before first (most overdue first), then a few new ones; one card per word."""
    seen = sorted((c for c in cards if c.last_review is not None), key=lambda c: c.due)
    new = sorted(
        (c for c in cards if c.last_review is None),
        key=lambda c: (c.item_id, tasks.FIRST_KIND.get(c.kind, 9)),
    )
    picked: list[Card] = []
    words: set[int] = set()
    new_count = 0
    for card in [*seen, *new]:
        if len(picked) >= size:
            break
        if card.item_id in words:
            continue
        if card.last_review is None:
            if new_count >= new_limit:
                continue
            new_count += 1
        picked.append(card)
        words.add(card.item_id)
    return picked


async def candidates(session: AsyncSession, document_id: int | None) -> list[Card]:
    query = select(Card).join(Item).where(Item.status != "ignoreret")
    if document_id is None:
        query = query.where(Card.due <= now())
    else:
        lesson = select(ItemSource.item_id).where(ItemSource.document_id == document_id)
        query = query.where(Card.item_id.in_(lesson))
    return list(await session.scalars(query))


async def next_due(session: AsyncSession) -> str:
    due = await session.scalar(
        select(func.min(Card.due)).join(Item).where(Item.status != "ignoreret")
    )
    if due is None:
        return "Slå nogle ord op, så laver jeg opgaver af dem."
    return f"Næste ord er klar {when(due - now())}."


def when(delta: timedelta) -> str:
    minutes = max(1, round(delta.total_seconds() / 60))
    if minutes < 60:
        return f"om {minutes} min"
    hours = round(minutes / 60)
    if hours < 36:
        return f"om ~{hours} t"
    return f"om {round(hours / 24)} dage"


async def update_status(session: AsyncSession, item: Item, rating: Rating) -> None:
    """set -> lærer on the first answer; kan once every card is known; back to lærer on a slip."""
    if item.status == "set":
        item.status = "lærer"
    if item.status == "kan" and rating == Rating.Again:
        item.status = "lærer"
    elif item.status == "lærer":
        stabilities = (
            await session.scalars(select(Card.stability).where(Card.item_id == item.id))
        ).all()
        if stabilities and all((s or 0) >= KNOWN_AFTER_DAYS for s in stabilities):
            item.status = "kan"


# --- Asking ---------------------------------------------------------------------------------


async def distractors(session: AsyncSession, item: Item) -> list[str]:
    rows = await session.scalars(
        select(Item.meaning_en)
        .where(Item.id != item.id, Item.status != "ignoreret", Item.meaning_en != item.meaning_en)
        .order_by(func.random())
        .limit(3)
    )
    return list(rows)


def button(quiz: Quiz, choice: object) -> str:
    return f"q:{quiz.id}:{quiz.position}:{choice}"


def short(text: str) -> str:
    return text if len(text) <= BUTTON_LENGTH else text[: BUTTON_LENGTH - 1] + "…"


async def ask(session: AsyncSession, quiz: Quiz) -> tuple[str, InlineKeyboardMarkup | None]:
    """Put the next task on screen, skipping cards that can't be asked, or end the round."""
    while quiz.position < len(quiz.card_ids):
        card = await session.get(Card, quiz.card_ids[quiz.position])
        # Loaded by id, not through card.item: in async code a lazy load can't run.
        item = await session.get(Item, card.item_id) if card is not None else None
        task = None
        if card is not None and item is not None and item.status != "ignoreret":
            others = await distractors(session, item) if card.kind == "meaning" else []
            task = tasks.build(card.kind, item, others)
        if card is None or task is None:
            # Not counted: the round just gets shorter.
            quiz.card_ids = [i for n, i in enumerate(quiz.card_ids) if n != quiz.position]
            continue
        header = f"🎯 {quiz.position + 1}/{len(quiz.card_ids)}"
        if quiz.title and quiz.position == 0:
            header += f" · {escape(quiz.title)}"
        text = f"{header}\n{task.prompt}" + ("\n✍️ Skriv svaret" if task.typed else "")
        quiz.current = {
            "card_id": card.id,
            "kind": task.kind,
            "text": text,
            "answer": task.answer,
            "reveal": task.reveal,
            "options": task.options,
            "correct": task.correct,
            "accepted": task.accepted,
            "forms": task.forms,
            "typed": task.typed,
            "asked_at": now().isoformat(),
        }
        options = [
            InlineKeyboardButton(short(option), callback_data=button(quiz, n))
            for n, option in enumerate(task.options)
        ]
        rows = [options[i : i + 2] for i in range(0, len(options), 2)]
        rows.append([InlineKeyboardButton("🤷 Ved ikke", callback_data=button(quiz, "x"))])
        return text, InlineKeyboardMarkup(rows)

    quiz.status = "done"
    quiz.current = None
    if not quiz.card_ids:
        return f"{NOTHING_DUE} {await next_due(session)}", None
    return (
        f"🏁 Færdig! {quiz.score}/{len(quiz.card_ids)} rigtige.\n{await next_due(session)}",
        None,
    )


async def start(update: Update, context: Context, document_id: int | None = None) -> None:
    found = services(context)
    async with found.sessions() as session:
        await sync_cards(session)
        cards = await candidates(session, document_id)
        if document_id is None:
            picked = choose(cards, ROUND_SIZE, NEW_PER_ROUND)
            title = None
        else:
            picked = choose(cards, LESSON_SIZE, LESSON_SIZE)
            document = await session.get(Document, document_id)
            title = document.source if document else None
        # Only one round at a time: a new one replaces whatever was left open.
        await session.execute(
            sql_update(Quiz).where(Quiz.status == "active").values(status="done", current=None)
        )
        if not picked:
            text = f"{NOTHING_DUE} {await next_due(session)}"
            await session.commit()
            await reply(update, text)
            return
        quiz = Quiz(title=title, card_ids=[card.id for card in picked], status="active")
        session.add(quiz)
        await session.flush()
        text, markup = await ask(session, quiz)
        await session.commit()
    await reply(update, text, reply_markup=markup)


async def command(update: Update, context: Context) -> None:
    await start(update, context)


# --- Answering ------------------------------------------------------------------------------


async def answer(
    context: Context,
    quiz_id: int,
    position: int,
    *,
    option: int | None = None,
    text: str | None = None,
) -> tuple[str, str, tuple[str, InlineKeyboardMarkup | None]] | None:
    """Grade one answer and move on. Returns the question, the feedback and what comes next.

    None when the answer is stale: an old message's button, or the same tap delivered twice.
    """
    async with services(context).sessions() as session:
        quiz = await session.get(Quiz, quiz_id, with_for_update=True)
        if quiz is None or quiz.status != "active" or quiz.position != position:
            return None
        task = quiz.current
        if task is None:
            return None
        gave_up = option is None and text is None
        given: str | None
        if gave_up:
            check, given = tasks.Check("wrong"), None
        elif option is not None:
            right = option == task["correct"]
            check, given = tasks.Check("right" if right else "wrong"), task["options"][option]
        else:
            check, given = tasks.check(task, text or ""), text

        at = now()
        asked = datetime.fromisoformat(task["asked_at"])
        card = await session.get(Card, task["card_id"])
        item = await session.get(Item, card.item_id) if card is not None else None
        if card is not None and item is not None:
            rating = RATINGS[check.result]
            schedule(card, rating, at)
            session.add(
                Review(
                    card_id=card.id,
                    rating=rating.value,
                    correct=check.result != "wrong",
                    answer=given,
                    response_ms=int((at - asked).total_seconds() * 1000),
                )
            )
            await session.flush()
            await update_status(session, item, rating)

        if check.result != "wrong":
            quiz.score += 1
        quiz.position += 1
        quiz.current = None
        question = task["text"]
        shown = tasks.feedback(task, check, gave_up=gave_up)
        following = await ask(session, quiz)
        await session.commit()
    return question, shown, following


async def on_button(update: Update, context: Context) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()
    _, first, *rest = query.data.split(":")
    if first == "lesson":
        await start(update, context, document_id=int(rest[0]))
        return
    position, choice = int(rest[0]), rest[1]
    option = None if choice == "x" else int(choice)
    result = await answer(context, int(first), position, option=option)
    if result is None:
        return
    question, shown, (text, markup) = result
    # The question keeps its place in the chat, now with the answer under it.
    await query.edit_message_text(f"{question}\n\n{shown}", parse_mode=ParseMode.HTML)
    await reply(update, text, reply_markup=markup)


async def on_typed(update: Update, context: Context) -> bool:
    """A text that answers the open typed question. False when it's something else."""
    message = update.effective_message
    if message is None or not message.text:
        return False
    async with services(context).sessions() as session:
        quiz = await session.scalar(
            select(Quiz).where(Quiz.status == "active").order_by(Quiz.id.desc()).limit(1)
        )
    task: dict[str, Any] | None = quiz.current if quiz else None
    if quiz is None or task is None or not task.get("typed"):
        return False
    if now() - datetime.fromisoformat(task["asked_at"]) > TYPED_WINDOW:
        return False
    result = await answer(context, quiz.id, quiz.position, text=message.text)
    if result is None:
        return False
    _, shown, (text, markup) = result
    await reply(update, shown)
    await reply(update, text, reply_markup=markup)
    return True
