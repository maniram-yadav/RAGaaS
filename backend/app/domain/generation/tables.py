"""Showing the results of spreadsheets as Markdown (plan §4.4, STORY-033).

The table, and everything said about how it came about, are written here from the
computed result. The LLM only adds a few sentences, and those are dropped if they
state a number that isn't in the result.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from decimal import Decimal

from app.domain.generation.errors import InvalidMarkdownError
from app.domain.generation.markdown import MarkdownOutputParser
from app.domain.processing.tabular_answer import TabularAnswer
from app.domain.processing.tabular_text import (
    MAX_CELL_LENGTH,
    format_cell,
    remarks,
    result_table,
    statement,
)
from app.domain.retrieval import TableResult

logger = logging.getLogger(__name__)

_MARKER = re.compile(r" ?\[\d{1,3}(?:\s*,\s*\d{1,3})*\](?!\()")
#: A minus sign only counts where it can't be a hyphen, as in "2024-03".
_NUMBER = re.compile(r"(?:(?<![\w.)])[-−])?\d+(?:,\d{3})*(?:\.\d+)?")
#: "1.2 million" and "12%" have another value than the digits.
_SCALED = re.compile(
    r"\d\s*(?:%|‰|(?:percent|hundred|thousand|million|billion|trillion|lakh|crore|bn|[km])\b)",
    re.IGNORECASE,
)
_NUMBER_WORDS = re.compile(
    r"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(?:thir|four|fif|six|seven"
    r"|eigh|nine)teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?"
    r"|millions?|billions?|dozens?|twice|doubled?|tripled?|half|third|quarter)\b",
    re.IGNORECASE,
)
# An underscore within a word is no Markdown, and "order_id" is a common name.
_MARKDOWN = re.compile(r"[\\`*\[\]<>|~]|(?<![^\W_])_|_(?![^\W_])|&(?=#?\w+;)")


def needs_narrative(result: TableResult) -> bool:
    """Whether there is anything for the LLM to say. "No rows match" needs no words of its own."""
    return result.answer.value is not None or bool(result.answer.rows)


def render_results(narrative: str, question: str, results: Sequence[TableResult]) -> str:
    """Return the answer: a narrative, and each result as a table with its source `[n]`.

    `narrative` is what the LLM wrote. It is replaced by a plain statement of the
    results if it can't be relied on.
    """
    text = _checked(narrative, question, results)
    if text is None:
        text = "\n\n".join(_escape(statement(result.answer)) for result in results)
    return "\n\n".join([text, *(_render(n, result) for n, result in enumerate(results, start=1))])


def render_unanswered(results: Sequence[TableResult]) -> str:
    """Say which spreadsheets might have answered the question, and why they didn't."""
    blocks = []
    for result in results:
        reasons = [
            _escape(part.reason if part.text is None else f"“{part.text}”: {part.reason}")
            for part in result.answer.unresolved
        ]
        blocks.append(
            f"No answer was computed from {_name(result)}:\n\n"
            + "\n".join(f"- {reason}" for reason in reasons)
        )
    return "\n\n".join(blocks)


def _checked(narrative: str, question: str, results: Sequence[TableResult]) -> str | None:
    """Return the narrative as clean Markdown, or `None` if it can't be relied on."""
    if not narrative.strip() or not all(map(needs_narrative, results)):
        return None
    try:
        # The source is cited next to the table.
        text = _MARKER.sub("", MarkdownOutputParser().parse(narrative))
    except InvalidMarkdownError:
        return None
    if any(line.lstrip().startswith("|") for line in text.split("\n")):
        logger.warning("Dropped a narrative with a table of its own")
        return None
    known = "\n".join([question, *(f"{r.source}\n{r.content}" for r in results)])
    values = [r.answer.value for r in results if r.answer.value is not None]
    if not _has_only_known_numbers(text, known, values) or not all(
        any(_is_rounded(number, value) for number in _numbers(text)) for value in values
    ):
        # Not the text itself, which quotes the user's data.
        logger.warning("Dropped a narrative that doesn't match the computed result")
        return None
    return text


def _has_only_known_numbers(text: str, known: str, values: Sequence[int | float]) -> bool:
    known_numbers = _numbers(known)
    for number in _numbers(text):
        if number not in known_numbers and not any(_is_rounded(number, v) for v in values):
            return False
    for pattern in (_SCALED, _NUMBER_WORDS):
        found = {_compact(match[0]) for match in pattern.finditer(text)}
        if not found <= {_compact(match[0]) for match in pattern.finditer(known)}:
            return False
    return True


def _compact(text: str) -> str:
    return "".join(text.casefold().split())


def _numbers(text: str) -> set[Decimal]:
    return {
        Decimal(match[0].replace(",", "").replace("−", "-")) for match in _NUMBER.finditer(text)
    }


def _is_rounded(number: Decimal, value: int | float) -> bool:
    """Whether `number` is `value`, or `value` rounded to two or more decimals."""
    exact = Decimal(format_cell(value))
    if number == exact:
        return True
    decimals = -int(number.as_tuple().exponent)
    if decimals < 2:
        return False
    return bool(number) and abs(number - exact) <= Decimal(5).scaleb(-decimals - 1)


def _render(number: int, result: TableResult) -> str:
    answer = result.answer
    verb = "Found in" if answer.aggregation is None else "Computed from"
    blocks = [f"{verb} {_name(result)} [{number}]:"]
    header, rows = result_table(answer)
    if rows:
        blocks.append("\n".join(map(_row, [header, ["---"] * len(header), *rows])))
    notes = remarks(answer)
    if _is_cut(answer):
        notes.append("Long cells are cut short.")
    blocks.append("\n".join(f"- {_escape(note)}" for note in notes))
    return "\n\n".join(blocks)


def _is_cut(answer: TabularAnswer) -> bool:
    return any(
        isinstance(cell, str) and len(cell) > MAX_CELL_LENGTH
        for row in answer.rows
        for cell in row.values()
    )


def _row(cells: Sequence[str]) -> str:
    return f"| {' | '.join(map(_escape, cells))} |"


def _name(result: TableResult) -> str:
    sheet = result.answer.table_name
    return _code(result.source) + (f", sheet {_code(sheet)}" if sheet is not None else "")


def _code(text: str) -> str:
    # Names are user input: inside a code span they can't add Markdown.
    return f"`{' '.join(text.split()).replace('`', chr(39))}`"


def _escape(text: str) -> str:
    """Cells and names are user input, and must show as they are, on one line.

    An escaped "[1]" is no citation either.
    """
    return _MARKDOWN.sub(r"\\\g<0>", " ".join(text.split()))
