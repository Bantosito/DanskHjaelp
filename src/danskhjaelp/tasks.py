"""Quiz tasks built from saved words, and how answers are checked.

Everything here comes from what lookups already saved, so a quiz never calls the model.
"""

import random
import re
from dataclasses import dataclass, field
from html import escape
from typing import Any, Literal

from danskhjaelp.db import Item

Result = Literal["right", "almost", "wrong"]

# The order a new word is met in: recognise it before producing it.
FIRST_KIND = {"meaning": 0, "gender": 1, "gap": 2, "recall": 3}

_WORD = re.compile(r"\w+")
_EDGES = " \t\n.,!?;:\"'«»“”„()"
_LEADING = ("at ", "en ", "et ")


@dataclass
class Task:
    kind: str
    prompt: str  # HTML
    answer: str  # the right answer, as shown after
    reveal: str  # HTML: the word, its meaning and example, shown after answering
    options: list[str] = field(default_factory=list)  # empty: typed answer
    correct: int | None = None
    accepted: list[str] = field(default_factory=list)  # typed answers that count as right
    forms: list[str] = field(default_factory=list)  # other forms, for "right word, wrong form"

    @property
    def typed(self) -> bool:
        return not self.options


@dataclass
class Check:
    result: Result
    note: str | None = None  # HTML


def kinds_for(item: Item) -> list[str]:
    """Which cards a word gets. Gender only for nouns, a gap only if its example has a form."""
    kinds = ["meaning", "recall"]
    if item.part_of_speech == "substantiv" and item.gender in ("en", "et"):
        kinds.append("gender")
    if gap_in(item) is not None:
        kinds.append("gap")
    return kinds


def gap_in(item: Item) -> tuple[int, int, str] | None:
    """Where a form of the word appears in its example, preferring one that isn't the base form."""
    forms = {form.lower() for form in item.forms if " " not in form}
    matches = [
        (match.start(), match.end(), match.group())
        for match in _WORD.finditer(item.example)
        if match.group().lower() in forms
    ]
    if not matches:
        return None
    lemma = item.lemma.lower()
    return next((m for m in matches if m[2].lower() != lemma), matches[0])


def reveal(item: Item) -> str:
    gender = f"{item.gender} " if item.gender else ""
    return (
        f"<b>{escape(gender + item.lemma)}</b> = {escape(item.meaning_en)}\n"
        f"<i>Eks:</i> {escape(item.example)}"
    )


def build(
    kind: str, item: Item, distractors: list[str], rng: random.Random | None = None
) -> Task | None:
    """The task for one card, or None when it can't be asked (yet)."""
    rng = rng or random.Random()
    shown = reveal(item)
    if kind == "meaning":
        others = [d for d in dict.fromkeys(distractors) if d != item.meaning_en][:3]
        if not others:
            return None  # one option isn't a question; this waits until there are more words
        options = [item.meaning_en, *others]
        rng.shuffle(options)
        return Task(
            kind,
            f"Hvad betyder <b>{escape(item.lemma)}</b>?",
            item.meaning_en,
            shown,
            options=options,
            correct=options.index(item.meaning_en),
        )
    if kind == "recall":
        accepted = sorted({normalize(item.lemma), *(normalize(form) for form in item.forms)})
        return Task(
            kind,
            f"Hvad hedder <b>{escape(item.meaning_en)}</b> på dansk?",
            item.lemma,
            shown,
            accepted=accepted,
        )
    if kind == "gender":
        if item.gender not in ("en", "et"):
            return None
        return Task(
            kind,
            f"<b>___ {escape(item.lemma)}</b>: en eller et?",
            item.gender,
            shown,
            options=["en", "et"],
            correct=["en", "et"].index(item.gender),
        )
    if kind == "gap":
        found = gap_in(item)
        if found is None:
            return None
        start, end, form = found
        sentence = escape(item.example[:start]) + "___" + escape(item.example[end:])
        hint = item.lemma if form.lower() != item.lemma.lower() else f"🇬🇧 {item.meaning_en}"
        return Task(
            kind,
            f"Udfyld: {sentence}\n<i>({escape(hint)})</i>",
            form.lower(),
            shown,
            accepted=[form.lower()],
            forms=[f.lower() for f in item.forms if f.lower() != form.lower()],
        )
    return None


def normalize(text: str) -> str:
    text = " ".join(text.lower().split()).strip(_EDGES)
    for leading in _LEADING:
        if text.startswith(leading) and len(text) > len(leading):
            text = text[len(leading) :]
    return text


def check(task: dict[str, Any], text: str) -> Check:
    """Grade a typed answer. A small typo is 'almost': it comes back sooner, without a penalty."""
    given = normalize(text)
    accepted: list[str] = task["accepted"]
    if given in accepted:
        return Check("right")
    if given in task.get("forms", []):
        return Check("wrong", f"Rigtigt ord, men her hedder det <b>{escape(task['answer'])}</b>.")
    for right in accepted:
        allowed = 1 if len(right) < 8 else 2
        if len(right) >= 4 and distance(given, right) <= allowed:
            return Check("almost", f"Det staves <b>{escape(right)}</b>.")
    return Check("wrong")


def distance(a: str, b: str) -> int:
    """Edit distance: how many letters to add, remove or change to turn a into b."""
    previous = list(range(len(b) + 1))
    for i, letter in enumerate(a, 1):
        current = [i]
        for j, other in enumerate(b, 1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (letter != other))
            )
        previous = current
    return previous[-1]


def feedback(task: dict[str, Any], check: Check, gave_up: bool = False) -> str:
    if check.result == "right":
        head = "✅ Rigtigt!"
    elif check.result == "almost":
        head = "🟡 Næsten!"
    elif gave_up:
        head = f"🤷 Svaret er <b>{escape(task['answer'])}</b>."
    else:
        head = f"❌ Det rigtige svar er <b>{escape(task['answer'])}</b>."
    lines = [head]
    if check.note:
        lines.append(check.note)
    lines.append(task["reveal"])
    return "\n".join(lines)
