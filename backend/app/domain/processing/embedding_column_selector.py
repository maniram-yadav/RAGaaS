"""`EmbeddingMatchColumnSelector` — match a question to columns without an LLM (plan §4.2).

Every word of the question has to be accounted for: as part of a column or
table name, as a sample value, as an aggregate word ("total") or as a filler
word. The confidence is that of the word with the weakest match, because a word
that is not understood may be a condition ("in March"), and ignoring it would
give a wrong answer that looks right.

Filler and aggregate words are English. Other languages match less and so end
up with a low confidence, which leaves the question to the next strategy.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.domain.processing.column_profile import TabularColumnProfile
from app.domain.processing.column_selection import (
    MIN_CONFIDENCE,
    AnswerMode,
    ColumnSelection,
    ColumnSelectionStrategy,
    group_by_table,
)
from app.domain.processing.embedding import IEmbeddingProvider, Vector
from app.domain.processing.errors import EmbeddingProviderError
from app.domain.processing.tabular_store import AggregateFunction, Aggregation

logger = logging.getLogger(__name__)

# How much each kind of match is trusted. Those above `MIN_CONFIDENCE` point to
# a column by themselves. A word matched by embedding counts as its cosine similarity.
_FULL_NAME = 1.0
_SAMPLE_VALUE = 0.9
_PART_OF_NAME = 0.75
#: In the description, or in a name whose last word isn't in the question. That
#: word says what a column holds: "customer" doesn't ask for "Customer Notes".
_WEAK = 0.5
#: Upper limit when the question can be read in more than one way.
_AMBIGUOUS = 0.5

_NUMERIC_DTYPES = {"integer", "float"}
_MAX_EMBEDDED_NAME = 200

# None of these may restrict or change what is asked for. "not", "over", "last",
# "who" and "may" (the month), for example, are left out on purpose.
_FILLER_WORDS = frozenset(
    "a all an and any are as at be been by calculate can compute could did display do does each "
    "every find for from get give had has have i in is it its list me my of on or our per please "
    "show tell that the their there these this those to us was we were what which with would you "
    "column columns data document file sheet spreadsheet table".split()
)
_ROW_WORDS = frozenset({"row", "rows", "record", "records", "entry", "entries"})
#: Words asking for what a text says. They only affect the answer mode.
_DESCRIPTIVE_WORDS = frozenset(
    "about complain complains describe describes discuss discusses mention mentions say "
    "says".split()
)
#: Longer phrases first.
_AGGREGATE_PHRASES: tuple[tuple[tuple[str, ...], AggregateFunction], ...] = (
    (("total", "number", "of"), AggregateFunction.COUNT),
    (("number", "of"), AggregateFunction.COUNT),
    (("how", "many"), AggregateFunction.COUNT),
    (("count",), AggregateFunction.COUNT),
    (("total",), AggregateFunction.SUM),
    (("sum",), AggregateFunction.SUM),
    (("average",), AggregateFunction.AVG),
    (("avg",), AggregateFunction.AVG),
    (("mean",), AggregateFunction.AVG),
)
_AGGREGATE_WORDS = {phrase[0] for phrase, _ in _AGGREGATE_PHRASES if len(phrase) == 1}

_POSSESSIVE = re.compile(r"['’]s\b", re.IGNORECASE)
_CAMEL_CASE = re.compile(r"(?<=[a-z])(?=[A-Z])")
# Comparison signs are kept as words, as they are conditions too.
_WORD = re.compile(r"[^\W_]+|[<>≤≥≠]|!=")


@dataclass(frozen=True, slots=True)
class _Word:
    text: str
    stem: str
    is_filler: bool


@dataclass(slots=True)
class _TableMatch:
    """How one table accounts for the words of the question."""

    name: str | None
    #: Position of every word that needs an explanation -> how well it has one.
    weights: dict[int, float] = field(default_factory=dict)
    #: Matched columns, and whether they were named (rather than one of their values).
    columns: dict[str, bool] = field(default_factory=dict)
    aggregation: Aggregation | None = None
    mode: AnswerMode = AnswerMode.ANALYTICAL
    is_ambiguous: bool = False

    @property
    def confidence(self) -> float:
        if not self.columns and self.aggregation is None:
            return 0.0
        weakest = min(self.weights.values(), default=1.0)
        return min(weakest, _AMBIGUOUS) if self.is_ambiguous else weakest

    @property
    def rank(self) -> tuple[float, float]:
        return self.confidence, sum(self.weights.values())


class EmbeddingMatchColumnSelector(ColumnSelectionStrategy):
    """Matches by keyword, and by embedding the words that keywords can't explain.

    The embedding provider is only called if keywords alone aren't conclusive.
    If it fails, the result of the keywords is returned.
    """

    def __init__(self, embedding_provider: IEmbeddingProvider) -> None:
        self._embedding_provider = embedding_provider

    async def select(
        self, question: str, profiles: Sequence[TabularColumnProfile]
    ) -> ColumnSelection | None:
        if not profiles:
            return None
        words = _question_words(question)
        tables = group_by_table(profiles)
        matches = [_match_table(words, name, columns) for name, columns in tables.items()]
        unexplained = [
            word.text
            for position, word in enumerate(words)
            if all(match.weights.get(position, 1.0) < MIN_CONFIDENCE for match in matches)
        ]
        if unexplained and all(match.confidence < MIN_CONFIDENCE for match in matches):
            similarities = await self._similarities(" ".join(unexplained), profiles)
            matches = [
                _match_table(words, name, columns, similarities)
                for name, columns in tables.items()
            ]

        best = max(matches, key=lambda match: match.rank)
        if not best.columns and best.aggregation is None:
            return None
        confidence = best.confidence
        if sum(match.confidence >= MIN_CONFIDENCE for match in matches) > 1:
            confidence = min(confidence, _AMBIGUOUS)
        return ColumnSelection(
            table_name=best.name,
            columns=tuple(
                profile.column_name
                for profile in tables[best.name]
                if profile.column_name in best.columns
            ),
            mode=best.mode,
            aggregation=best.aggregation,
            confidence=confidence,
        )

    async def _similarities(
        self, text: str, profiles: Sequence[TabularColumnProfile]
    ) -> dict[tuple[str | None, str], float]:
        """Return how similar `text` is to each column, from 0 to 1."""
        try:
            vectors = await self._embedding_provider.embed_documents(
                [
                    f"{profile.column_name[:_MAX_EMBEDDED_NAME]}: {profile.description}"
                    for profile in profiles
                ]
            )
            query = await self._embedding_provider.embed_query(text)
        except EmbeddingProviderError as exc:
            logger.warning("Matching columns by keyword only: %s", exc)
            return {}
        return {
            (profile.table_name, profile.column_name): _similarity(query, vector)
            for profile, vector in zip(profiles, vectors, strict=True)
        }


def _match_table(
    words: Sequence[_Word],
    table_name: str | None,
    profiles: Sequence[TabularColumnProfile],
    similarities: Mapping[tuple[str | None, str], float] | None = None,
) -> _TableMatch:
    match = _TableMatch(table_name)
    table_stems = _stems(table_name or "")
    names = {profile.column_name: _stems(profile.column_name) for profile in profiles}
    named_table_at = _match_whole_names(match, words, table_stems, names, profiles)
    functions = _find_functions(match, words)

    related = {
        profile.column_name: {*names[profile.column_name], *_stems(profile.description)}
        for profile in profiles
    }
    question_stems = {word.stem for word in words if not word.is_filler}
    for position, word in enumerate(words):
        if position in match.weights or position in functions or _needs_no_match(word):
            continue
        overlaps = {
            name: len(question_stems.intersection(stems))
            for name, stems in names.items()
            if word.stem in stems and stems[-1] in question_stems
        }
        if overlaps:
            most = max(overlaps.values())
            _add(match, [position], _PART_OF_NAME, [n for n, k in overlaps.items() if k == most])
        elif word.stem in table_stems:
            match.weights[position] = _PART_OF_NAME
        else:
            scores = {
                name: max(
                    _WEAK if word.stem in related[name] else 0.0,
                    (similarities or {}).get((table_name, name), 0.0),
                )
                for name in names
            }
            best = max(scores.values())
            close = [n for n, score in scores.items() if score >= min(best, MIN_CONFIDENCE)]
            _add(match, [position], best, close if best else [])

    _set_aggregation(match, words, functions, named_table_at, profiles)
    return match


def _match_whole_names(
    match: _TableMatch,
    words: Sequence[_Word],
    table_stems: tuple[str, ...],
    names: Mapping[str, tuple[str, ...]],
    profiles: Sequence[TabularColumnProfile],
) -> set[int]:
    """Match whole names and sample values, longest first.

    Returns the positions of the words that name the table.
    """
    values: dict[tuple[str, ...], list[str]] = {}
    for profile in profiles:
        for value in profile.sample_values:
            # A "Total" row in the data must not make "total" a value.
            if isinstance(value, str) and not _AGGREGATE_WORDS.issuperset(_stems(value)):
                values.setdefault(_stems(value), []).append(profile.column_name)

    named_table_at: set[int] = set()
    for length in range(len(words), 0, -1):
        for start in range(len(words) - length + 1):
            span = range(start, start + length)
            if any(i in match.weights for i in span) or all(words[i].is_filler for i in span):
                continue
            stems = tuple(words[i].stem for i in span)
            columns = [name for name, name_stems in names.items() if name_stems == stems]
            if stems == table_stems:
                named_table_at.update(span)
            if columns:
                _add(match, span, _FULL_NAME, columns)
            elif stems == table_stems:
                match.weights.update(dict.fromkeys(span, _FULL_NAME))
            elif stems in values:
                _add(match, span, _SAMPLE_VALUE, list(dict.fromkeys(values[stems])), named=False)
    return named_table_at


def _add(
    match: _TableMatch,
    positions: Sequence[int],
    weight: float,
    columns: Sequence[str],
    *,
    named: bool = True,
) -> None:
    """Record that `columns` explain the words; more than one means it's unclear which."""
    match.weights.update(dict.fromkeys(positions, weight))
    match.is_ambiguous |= len(columns) > 1
    for column in columns:
        match.columns[column] = match.columns.get(column, False) or named


def _find_functions(
    match: _TableMatch, words: Sequence[_Word]
) -> dict[int, AggregateFunction]:
    """Return the function each aggregate word stands for, by position.

    "total" in a column named "Order Total" may or may not ask for a sum, so it
    only counts, as ambiguous, if no other word asks for a function.
    """
    outside: dict[int, AggregateFunction] = {}
    inside: dict[int, AggregateFunction] = {}
    position = 0
    while position < len(words):
        for phrase, function in _AGGREGATE_PHRASES:
            span = range(position, position + len(phrase))
            if tuple(word.text for word in words[position : span.stop]) == phrase:
                is_name = any(i in match.weights for i in span)
                (inside if is_name else outside).update(dict.fromkeys(span, function))
                position = span.stop
                break
        else:
            position += 1
    if not outside and inside:
        match.is_ambiguous = True
        return inside
    return outside


def _set_aggregation(
    match: _TableMatch,
    words: Sequence[_Word],
    functions: Mapping[int, AggregateFunction],
    named_table_at: set[int],
    profiles: Sequence[TabularColumnProfile],
) -> None:
    numeric = [
        profile.column_name
        for profile in profiles
        if match.columns.get(profile.column_name) and profile.dtype in _NUMERIC_DTYPES
    ]
    if not functions:
        if any(word.text in _DESCRIPTIVE_WORDS for word in words):
            match.mode = AnswerMode.DESCRIPTIVE
        # "What was our revenue?" may well ask for the sum.
        match.is_ambiguous |= bool(numeric)
        return

    function = next(iter(functions.values()))
    match.is_ambiguous |= len(set(functions.values())) > 1
    if function is AggregateFunction.COUNT:
        # Only rows can be counted reliably: "how many customers" in a table of
        # orders asks for distinct customers, and "how many units" for a sum.
        last = max(position for position, found in functions.items() if found is function)
        counted = next(
            (i for i in range(last + 1, len(words)) if not words[i].is_filler), None
        )
        counts_rows = (
            counted is None or counted in named_table_at or words[counted].text in _ROW_WORDS
        )
        match.is_ambiguous |= not counts_rows
        match.aggregation = Aggregation(AggregateFunction.COUNT)
    elif numeric:
        match.is_ambiguous |= len(numeric) > 1
        match.aggregation = Aggregation(function, numeric[0])
    else:
        match.is_ambiguous = True


def _needs_no_match(word: _Word) -> bool:
    return word.is_filler or word.text in _ROW_WORDS or word.text in _DESCRIPTIVE_WORDS


def _question_words(question: str) -> list[_Word]:
    return [
        _Word(
            text=word.casefold(),
            stem=_stem(word.casefold()),
            # "US", "IT" and "grade A" are not filler, unlike "us", "it" and "a".
            is_filler=word.casefold() in _FILLER_WORDS and (index == 0 or word.islower()),
        )
        for index, word in enumerate(_split(question))
    ]


def _stems(text: str) -> tuple[str, ...]:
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


def _similarity(left: Vector, right: Vector) -> float:
    lengths = math.hypot(*left) * math.hypot(*right)
    if not lengths:
        return 0.0
    cosine = sum(a * b for a, b in zip(left, right, strict=True)) / lengths
    return min(max(cosine, 0.0), 1.0)
