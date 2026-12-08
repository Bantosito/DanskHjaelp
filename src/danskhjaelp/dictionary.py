"""The Claude-backed dictionary: explains Danish words and turns them into structured entries."""

import base64
import json
from typing import Literal, Protocol

import anthropic
from anthropic.types.beta import (
    BetaContentBlockParam,
    BetaOutputConfigParam,
    BetaUserMessageParam,
)
from pydantic import BaseModel, ConfigDict

PartOfSpeech = Literal[
    "substantiv",
    "verbum",
    "adjektiv",
    "adverbium",
    "pronomen",
    "præposition",
    "konjunktion",
    "talord",
    "udtryk",
    "andet",
]


Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lemma: str
    part_of_speech: PartOfSpeech
    gender: Literal["en", "et"] | None
    forms: list[str]
    forms_display: str
    meaning_da: str
    meaning_en: str
    example: str
    confusables: str | None
    uncertain: bool
    direction: Literal["da-en", "en-da"]


class Correction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    note_da: str
    entry: Entry


class PageLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    written: str
    danish: str
    meaning: str | None
    sure: bool
    options: list[str]
    tip: str | None
    better_meaning: str | None


class PageReading(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[PageLine]


ImageType = Literal["image/jpeg", "image/png", "image/gif", "image/webp"]


class DictionaryError(Exception):
    """The dictionary couldn't produce an answer. The message is safe to log, not to show."""


class Dictionary(Protocol):
    async def look_up(self, text: str) -> Entry: ...

    async def correct(self, entry: Entry, correction: str) -> Correction: ...

    async def explain_in_english(self, entry: Entry) -> str: ...

    async def read_page(
        self, *, image: bytes | None = None, image_type: ImageType = "image/jpeg", text: str = ""
    ) -> PageReading:
        """Turn a photo of a word list, or a typed list, into checked lines."""
        ...

    async def check(self) -> str:
        """Confirm the model can be reached, without paying for a request. Returns the model."""
        ...


SYSTEM = """You are the dictionary inside DanskHjælp, a Danish learning bot. The learner is an adult \
at intermediate level (lavere mellemniveau) who knows English.

The user message is a lookup: a Danish word or phrase in any inflected form, or an English word or \
phrase to translate into Danish. It may be followed by the sentence where the learner met it, or by \
the learner's own note on its meaning (in any language); use either to choose the right meaning, \
but don't copy a mistake from the note.

Return one entry for the Danish headword:
- lemma: the dictionary form (stort → stor, købte → købe, huset → hus). For a phrase, its usual form.
- part_of_speech
- gender: "en" or "et" for nouns, otherwise null.
- forms: every inflected form in lowercase, including the lemma. Nouns: indefinite and definite, \
singular and plural (bil, bilen, biler, bilerne). Verbs: infinitive, present, past, past participle \
(købe, køber, købte, købt). Adjectives: common, neuter and plural/definite, plus comparative and \
superlative when they exist (stor, stort, store, større, størst). Phrases: just the phrase.
- forms_display: the forms as a learner reads them, for example "stor · stort · store — større · \
størst", "en bil · bilen · biler · bilerne" or "at købe · køber · købte · har købt".
- meaning_da: a short explanation in simple Danish at the learner's level, never just the English word.
- meaning_en: the English translation, with alternatives separated by commas.
- example: one natural, everyday Danish sentence using the word. If the learner gave a sentence, \
you may use it.
- confusables: a short Danish note about a word it is commonly confused with, like \
"stor ≠ høj (om personer)", or null when there is no common confusion.
- uncertain: true when you are not sure about the forms, gender or meaning, for example for rare, \
slang or regional words, or ambiguous input. A wrong entry teaches the learner a mistake they will \
drill for weeks, so mark uncertainty rather than guess.
- direction: "da-en" if the lookup was Danish, "en-da" if it was English.

Follow standard Danish spelling and inflection as in Den Danske Ordbog and Retskrivningsordbogen."""

CORRECTION = """The learner tapped "Ret" on this entry and sent a correction. Learners are sometimes \
wrong. If the correction is right in standard Danish, apply it and set accepted to true. If it is \
wrong, return the entry unchanged and set accepted to false. Either way, write note_da: one or two \
short sentences in simple Danish saying what changed or why it was not changed."""

ENGLISH = """Explain this Danish word to the learner in English, in at most 120 words: what it \
means, how it is used, any grammar that trips learners up (gender, irregular forms, word order), \
and how it differs from words it is confused with. Plain text only, no markdown."""


READ = """You read word lists inside DanskHjælp, a Danish learning bot. The learner is an adult at \
intermediate level who knows English.

The learner sends their own word list from a Danish lesson: a photo of a handwritten page, \
or typed text. Each line is usually a Danish word or phrase, a dash, and the learner's own meaning \
in English or another language. Some lines have no meaning, are unfinished, or have crossed-out parts.

Return every line that holds a Danish word or phrase, in page order. Skip headings, dates, \
crossed-out text and empty lines. For each line:
- written: the Danish exactly as you read it, misspellings included.
- danish: the Danish the learner meant, spelled correctly and ready to look up. Keep "at" before \
verbs, "en"/"et" before nouns and whole phrases as written ("at gå op i", "en bekendt"). Keep the \
form on the page ("hejser" stays "hejser"); the dictionary finds the base form later.
- meaning: the learner's meaning as written, in its own language, or null if there is none.
- sure: true only when the handwriting is clear and "danish" is a real Danish word or phrase that \
matches what is written. False when you had to guess a letter, corrected the spelling to a word \
that differs a lot, or the line is unfinished (like "kap..."). Typed text is clear by definition, \
so it is unsure only for a misspelling or an unfinished line. An inflected form is not a reason \
to be unsure.
- options: when not sure, up to three likely Danish readings, best first; "danish" must be the \
first. Empty when sure.
- tip: when the learner's meaning is wrong or clearly imprecise, one short English sentence saying \
what the Danish means, like "måder means ways; reasons is grunde". Null when the meaning is fine \
or missing. Don't nitpick near-synonyms.
- better_meaning: with a tip, the corrected meaning in the learner's language. Otherwise null."""


class ClaudeDictionary:
    def __init__(
        self,
        api_key: str,
        model: str,
        effort: Effort,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self._client = client or anthropic.AsyncAnthropic(api_key=api_key)
        self._model = model
        self._output_config: BetaOutputConfigParam = {"effort": effort}

    async def look_up(self, text: str) -> Entry:
        return await self._parse(text, Entry)

    async def read_page(
        self, *, image: bytes | None = None, image_type: ImageType = "image/jpeg", text: str = ""
    ) -> PageReading:
        content: list[BetaContentBlockParam] = []
        if image is not None:
            data = base64.standard_b64encode(image).decode()
            content.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": image_type, "data": data},
                }
            )
        content.append({"type": "text", "text": text or "Read this page."})
        # A full page can hold 40 lines, each with several fields.
        return await self._parse(content, PageReading, system=READ, max_tokens=16000)

    async def check(self) -> str:
        # Reading the model's details is free and fails the same way a lookup would on a bad key.
        model = await self._client.models.retrieve(self._model)
        return model.id

    async def correct(self, entry: Entry, correction: str) -> Correction:
        message = f"{CORRECTION}\n\nEntry:\n{entry.model_dump_json()}\n\nCorrection:\n{correction}"
        return await self._parse(message, Correction)

    async def explain_in_english(self, entry: Entry) -> str:
        response = await self._client.beta.messages.create(
            model=self._model,
            max_tokens=4000,
            system=SYSTEM,
            output_config=self._output_config,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[
                {"role": "user", "content": f"{ENGLISH}\n\n{json.dumps(entry.model_dump())}"}
            ],
        )
        if response.stop_reason == "refusal":
            raise DictionaryError("the model declined to explain this entry")
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        if not text:
            raise DictionaryError(f"no explanation returned (stop reason {response.stop_reason})")
        return text

    async def _parse[T: BaseModel](
        self,
        message: str | list[BetaContentBlockParam],
        output: type[T],
        system: str = SYSTEM,
        max_tokens: int = 4000,
    ) -> T:
        response = await self._client.beta.messages.parse(
            model=self._model,
            max_tokens=max_tokens,
            system=system,
            output_config=self._output_config,
            output_format=output,
            # If the model declines, the API retries on a fallback model in the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[BetaUserMessageParam(role="user", content=message)],
        )
        if response.stop_reason == "refusal":
            raise DictionaryError("the model declined this lookup")
        if response.parsed_output is None:
            raise DictionaryError(f"no entry returned (stop reason {response.stop_reason})")
        return response.parsed_output
