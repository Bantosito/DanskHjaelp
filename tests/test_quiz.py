import random
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from danskhjaelp import tasks
from danskhjaelp.db import Card, Item
from danskhjaelp.lookup import apply_entry
from danskhjaelp.main import create_app
from danskhjaelp.quiz import choose, when
from tests.conftest import STOLT, STOR, FakeDictionary, FakeTelegram
from tests.test_app import HEADERS, ME, button_from, make_settings, message_from

NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)


def item_from(entry: Any, item_id: int = 1) -> Item:
    item = Item(id=item_id, status="set")
    apply_entry(item, entry)
    return item


def card(item_id: int, kind: str, seen: bool = False, due_hours: float = 0) -> Card:
    return Card(
        item_id=item_id,
        kind=kind,
        state=1,
        due=NOW + timedelta(hours=due_hours),
        last_review=NOW if seen else None,
    )


# --- Tasks, no database ---------------------------------------------------------------------


def test_cards_per_word() -> None:
    assert tasks.kinds_for(item_from(STOR)) == ["meaning", "recall", "gap"]
    noun = item_from(STOR)
    noun.part_of_speech, noun.gender = "substantiv", "et"
    assert "gender" in tasks.kinds_for(noun)


def test_gap_prefers_an_inflected_form() -> None:
    task = tasks.build("gap", item_from(STOR), [])
    assert task is not None
    assert "Det var et ___ problem for dem." in task.prompt
    assert "(stor)" in task.prompt
    assert task.accepted == ["stort"]


def test_gap_with_the_base_form_hints_in_english() -> None:
    task = tasks.build("gap", item_from(STOLT), [])
    assert task is not None
    assert "Hun er ___ af sin søn." in task.prompt
    assert "🇬🇧 proud" in task.prompt


def test_meaning_needs_another_word_to_choose_from() -> None:
    assert tasks.build("meaning", item_from(STOR), []) is None
    task = tasks.build("meaning", item_from(STOR), ["proud", "proud"], random.Random(1))
    assert task is not None
    assert sorted(task.options) == ["big, large, great", "proud"]
    assert task.correct is not None
    assert task.options[task.correct] == "big, large, great"


def test_typed_answers() -> None:
    gap = tasks.build("gap", item_from(STOR), [])
    recall = tasks.build("recall", item_from(STOLT), [])
    assert gap is not None and recall is not None
    as_stored = {
        "gap": {"accepted": gap.accepted, "forms": gap.forms, "answer": gap.answer},
        "recall": {"accepted": recall.accepted, "forms": recall.forms, "answer": recall.answer},
    }
    assert tasks.check(as_stored["gap"], " Stort. ").result == "right"
    wrong_form = tasks.check(as_stored["gap"], "store")
    assert wrong_form.result == "wrong"
    assert "Rigtigt ord" in (wrong_form.note or "")
    assert tasks.check(as_stored["recall"], "stolt").result == "right"
    assert tasks.check(as_stored["recall"], "stoltt").result == "almost"
    assert tasks.check(as_stored["recall"], "glad").result == "wrong"


def test_distance() -> None:
    assert tasks.distance("stolt", "stolt") == 0
    assert tasks.distance("stoit", "stolt") == 1
    assert tasks.distance("", "et") == 2


def test_round_puts_seen_words_first_and_limits_new_ones() -> None:
    cards = [
        card(1, "recall"),
        card(1, "meaning"),
        card(2, "meaning", seen=True, due_hours=-1),
        card(2, "gap", seen=True, due_hours=-5),
        card(3, "meaning"),
        card(4, "meaning"),
    ]
    picked = choose(cards, size=8, new_limit=2)
    assert [(c.item_id, c.kind) for c in picked] == [(2, "gap"), (1, "meaning"), (3, "meaning")]


def test_when() -> None:
    assert when(timedelta(minutes=9)) == "om 9 min"
    assert when(timedelta(hours=2, minutes=10)) == "om ~2 t"
    assert when(timedelta(days=3)) == "om 3 dage"


# --- Through Telegram, with a database ------------------------------------------------------


@pytest.fixture
def db_client(
    telegram: FakeTelegram, dictionary: FakeDictionary, clean_database: str
) -> Iterator[TestClient]:
    settings = make_settings(clean_database)
    with TestClient(create_app(settings, telegram, dictionary)) as test_client:
        yield test_client


def send(client: TestClient, message: str) -> None:
    response = client.post("/telegram/webhook", json=message_from(ME, message), headers=HEADERS)
    assert response.status_code == 200


def tap(client: TestClient, data: str) -> None:
    response = client.post("/telegram/webhook", json=button_from(ME, data), headers=HEADERS)
    assert response.status_code == 200


def options(message: dict[str, Any]) -> dict[str, str]:
    keyboard = message["reply_markup"]["inline_keyboard"]
    return {b["text"]: b["callback_data"] for row in keyboard for b in row}


def edits(telegram: FakeTelegram) -> list[str]:
    return [p["text"] for method, p in telegram.calls if method == "editMessageText"]


def run_sql(database: str, statement: str) -> list[Any]:
    engine = create_engine(database)
    with engine.begin() as connection:
        result = connection.execute(text(statement))
        rows = list(result) if result.returns_rows else []
    engine.dispose()
    return rows


@pytest.mark.db
def test_nothing_to_practise_yet(db_client: TestClient, telegram: FakeTelegram) -> None:
    send(db_client, "/quiz")
    assert "Intet at øve" in telegram.sent[-1]["text"]
    assert "Slå nogle ord op" in telegram.sent[-1]["text"]


@pytest.mark.db
def test_a_round_with_taps(
    db_client: TestClient, telegram: FakeTelegram, clean_database: str
) -> None:
    send(db_client, "stort")
    send(db_client, "proud")
    send(db_client, "/quiz")
    first = telegram.sent[-1]
    assert "🎯 1/2" in first["text"]
    assert "Hvad betyder <b>stor</b>?" in first["text"]
    assert options(first)["🤷 Ved ikke"] == "q:1:0:x"

    tap(db_client, options(first)["big, large, great"])
    assert "✅ Rigtigt!" in edits(telegram)[-1]
    second = telegram.sent[-1]
    assert "🎯 2/2" in second["text"]
    assert "Hvad betyder <b>stolt</b>?" in second["text"]

    calls = len(telegram.calls)
    tap(db_client, options(first)["big, large, great"])  # an old button does nothing
    assert len(telegram.calls) == calls + 1  # only the answerCallbackQuery

    tap(db_client, options(second)["big, large, great"])
    assert "❌ Det rigtige svar er <b>proud</b>." in edits(telegram)[-1]
    assert "🏁 Færdig! 1/2 rigtige." in telegram.sent[-1]["text"]

    reviews = run_sql(clean_database, "SELECT correct FROM reviews ORDER BY id")
    assert [row[0] for row in reviews] == [True, False]
    statuses = run_sql(clean_database, "SELECT status FROM items ORDER BY id")
    assert [row[0] for row in statuses] == ["lærer", "lærer"]
    # Answered cards move to the future; the rest stay due.
    due = run_sql(clean_database, "SELECT count(*) FROM cards WHERE due > now()")
    assert due[0][0] == 2


@pytest.mark.db
def test_typed_answers_and_typos(
    db_client: TestClient,
    telegram: FakeTelegram,
    clean_database: str,
) -> None:
    send(db_client, "stort")
    send(db_client, "proud")
    send(db_client, "/quiz")  # creates the cards
    run_sql(
        clean_database,
        "UPDATE cards SET last_review = now() - interval '3 days', "
        "due = CASE WHEN kind <> 'recall' THEN now() + interval '5 days' "
        "WHEN item_id = 1 THEN now() - interval '2 hours' ELSE now() - interval '1 hour' END",
    )
    send(db_client, "/quiz")
    assert "Hvad hedder <b>big, large, great</b> på dansk?" in telegram.sent[-1]["text"]
    assert "✍️ Skriv svaret" in telegram.sent[-1]["text"]

    send(db_client, "store")  # any form of the word counts
    assert telegram.sent[-2]["text"].startswith("✅ Rigtigt!")
    assert "Hvad hedder <b>proud</b> på dansk?" in telegram.sent[-1]["text"]

    send(db_client, "stoltt")
    assert telegram.sent[-2]["text"].startswith("🟡 Næsten!")
    assert "Det staves <b>stolt</b>." in telegram.sent[-2]["text"]
    assert "🏁 Færdig! 2/2 rigtige." in telegram.sent[-1]["text"]

    # The round is over, so a text is a lookup again, not an answer.
    send(db_client, "stolt")
    assert "<b>stolt</b> (adj.)" in telegram.sent[-1]["text"]
    ratings = run_sql(clean_database, "SELECT rating FROM reviews ORDER BY id")
    assert [row[0] for row in ratings] == [3, 2]  # Good, then Hard for the typo
