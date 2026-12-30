"""Splitting a question about a table into comparable words (STORY-030, STORY-031)."""

from __future__ import annotations

import re
from dataclasses import dataclass

# None of these may restrict or change what is asked for. "not", "over", "last",
# "who" and "may" (the month), for example, are left out on purpose.
FILLER_WORDS = frozenset(
    "a all an and any are as at be been by calculate can compute could did display do does each "
    "every find for from get give had has have i in is it its list me my of on or our per please "
    "show tell that the their there these this those to us was we were what which with would you "
    "column columns data document file sheet spreadsheet table".split()
)
ROW_WORDS = frozenset({"row", "rows", "record", "records", "entry", "entries"})

_POSSESSIVE = re.compile(r"['’]s\b", re.IGNORECASE)
_CAMEL_CASE = re.compile(r"(?<=[a-z])(?=[A-Z])")
# Comparison signs are kept as words, as they are conditions too.
_WORD = re.compile(r"[^\W_]+|[<>≤≥≠]|!=")


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    stem: str
    is_filler: bool


def question_words(question: str) -> list[Word]:
    return [
        Word(
            text=word.casefold(),
            stem=_stem(word.casefold()),
            # "US", "IT" and "grade A" are not filler, unlike "us", "it" and "a".
            is_filler=word.casefold() in FILLER_WORDS and (index == 0 or word.islower()),
        )
        for index, word in enumerate(_split(question))
    ]


def stems_of(text: str) -> tuple[str, ...]:
    return tuple(_stem(word.casefold()) for word in _split(text))


def _split(text: str) -> list[str]:
    words: list[str] = _WORD.findall(_CAMEL_CASE.sub(" ", _POSSESSIVE.sub("", text)))
    return words


def _stem(word: str) -> str:
    """Remove a plural ending. Both sides are stemmed, so it needn't be a real word."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("sses"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word
