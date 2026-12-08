from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from danskhjaelp.lesson import is_list, lesson_title, unsure
from danskhjaelp.main import create_app
from tests.conftest import FakeDictionary, FakeTelegram
from tests.test_app import HEADERS, ME, button_from, make_settings, message_from

PAGE = "stort - big\nstoit - proud\nstor - tall"


@pytest.fixture
def db_client(
    telegram: FakeTelegram, dictionary: FakeDictionary, clean_database: str
) -> Iterator[TestClient]:
    settings = make_settings(clean_database)
    with TestClient(create_app(settings, telegram, dictionary)) as test_client:
        yield test_client


def test_three_lines_make_a_list_two_do_not() -> None:
    assert is_list(PAGE)
    assert not is_list('stort\n"Det var et stort problem"')
    assert not is_list("stort\n\n\nproblem")


def test_lesson_title_is_danish() -> None:
    assert lesson_title(datetime(2026, 12, 7)) == "Lektion 7. dec"


def test_unsure_skips_answered_lines() -> None:
    lines: list[dict[str, Any]] = [
        {"sure": True, "choice": None},
        {"sure": False, "choice": None},
        {"sure": False, "choice": ""},
        {"sure": False, "choice": "stolt"},
    ]
    assert unsure(lines) == [1]


def edits(telegram: FakeTelegram) -> list[str]:
    return [p["text"] for method, p in telegram.calls if method == "editMessageText"]


def buttons(message: dict[str, Any]) -> list[str]:
    return [b["callback_data"] for row in message["reply_markup"]["inline_keyboard"] for b in row]


def words(dictionary: FakeDictionary) -> list[str]:
    """The word each lookup asked about, without the learner's note after it."""
    return [text.splitlines()[0] for text in dictionary.lookups]


def tap(client: TestClient, data: str) -> None:
    response = client.post("/telegram/webhook", json=button_from(ME, data), headers=HEADERS)
    assert response.status_code == 200


@pytest.mark.db
def test_pasted_list_is_checked_then_imported(
    db_client: TestClient, telegram: FakeTelegram, dictionary: FakeDictionary
) -> None:
    db_client.post("/telegram/webhook", json=message_from(ME, PAGE), headers=HEADERS)
    assert dictionary.pages == [PAGE]
    overview = telegram.sent[-1]
    assert "jeg læste 3 linjer" in overview["text"]
    assert "🤔 1 skal lige tjekkes" in overview["text"]
    assert buttons(overview) == ["les:1:check", "les:1:trust"]

    tap(db_client, "les:1:check")
    assert "Det ligner: <i>stoit</i>" in edits(telegram)[-1]

    tap(db_client, "les:1:pick:1:0")
    assert "stor means big; tall is høj" in edits(telegram)[-1]

    tap(db_client, "les:1:tips:1")
    done = edits(telegram)[-1]
    assert "er gemt!" in done
    assert "2 ord · 2 nye" in done
    # stort and stor share a base form, so it's looked up twice but saved once.
    assert sorted(words(dictionary)) == ["stolt", "stor", "stort"]
    assert "stolt\nThe learner's note: proud" in dictionary.lookups

    tap(db_client, "les:1:list")
    listing = edits(telegram)[-1]
    assert "<b>stor</b>" in listing
    assert "<b>stolt</b>" in listing
    assert "(big)" in listing  # the tip replaced "tall"


@pytest.mark.db
def test_a_second_tap_does_not_import_twice(
    db_client: TestClient, telegram: FakeTelegram, dictionary: FakeDictionary
) -> None:
    dictionary.reading.lines[2].tip = None
    db_client.post("/telegram/webhook", json=message_from(ME, PAGE), headers=HEADERS)
    tap(db_client, "les:1:trust")
    tap(db_client, "les:1:trust")
    assert len(dictionary.lookups) == 3
    assert "allerede gemt" in edits(telegram)[-1]


@pytest.mark.db
def test_written_answer_replaces_the_guess(
    db_client: TestClient, telegram: FakeTelegram, dictionary: FakeDictionary
) -> None:
    db_client.post("/telegram/webhook", json=message_from(ME, PAGE), headers=HEADERS)
    tap(db_client, "les:1:write:1")
    assert "Skriv ordet" in edits(telegram)[-1]
    db_client.post("/telegram/webhook", json=message_from(ME, "stolt"), headers=HEADERS)
    # The tips come next, as a new message.
    assert "tips om dine noter" in telegram.sent[-1]["text"]
    tap(db_client, "les:1:tips:0")
    assert "stolt" in words(dictionary)


@pytest.mark.db
def test_photo_is_read_as_a_page(
    db_client: TestClient, telegram: FakeTelegram, dictionary: FakeDictionary
) -> None:
    update = message_from(ME, "x")
    message = update["message"]
    del message["text"]
    message["photo"] = [{"file_id": "f1", "file_unique_id": "u1", "width": 900, "height": 1200}]
    db_client.post("/telegram/webhook", json=update, headers=HEADERS)
    assert dictionary.pages == [b"fake image"]
    assert "jeg læste 3 linjer" in telegram.sent[-1]["text"]


@pytest.mark.db
def test_lesson_warm_up_quizzes_its_words(
    db_client: TestClient, telegram: FakeTelegram, dictionary: FakeDictionary
) -> None:
    dictionary.reading.lines[2].tip = None
    db_client.post("/telegram/webhook", json=message_from(ME, PAGE), headers=HEADERS)
    tap(db_client, "les:1:trust")
    summary = telegram.calls[-1][1]
    assert buttons(summary) == ["les:1:list", "q:lesson:1"]
    tap(db_client, "q:lesson:1")
    warm_up = telegram.sent[-1]["text"]
    assert "🎯 1/2 · Lektion" in warm_up
    assert "Hvad betyder" in warm_up
