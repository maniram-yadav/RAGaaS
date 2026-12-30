"""Putting a `TabularAnswer` into words (STORY-033).

Everything here is plain text made from the computed result, without an LLM. The
prompt and the answer shown to the user are both built from it, so they agree.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

from app.domain.processing.tabular_answer import TabularAnswer
from app.domain.processing.tabular_store import (
    AggregateFunction,
    Aggregation,
    FilterOperator,
    RowFilter,
)

#: Longer cells are cut short, in the prompt and in the answer.
MAX_CELL_LENGTH = 300

_MIDNIGHT = re.compile(r"\d{4}-\d{2}-\d{2}T00:00:00")
_OPERATORS = {
    FilterOperator.EQ: "=",
    FilterOperator.NE: "≠",
    FilterOperator.LT: "<",
    FilterOperator.LTE: "≤",
    FilterOperator.GT: ">",
    FilterOperator.GTE: "≥",
}
_FUNCTIONS = {AggregateFunction.SUM: "sum", AggregateFunction.AVG: "average"}


def format_cell(cell: Any) -> str:
    """Return `cell` as text; blank cells are empty."""
    if cell is None:
        return ""
    if isinstance(cell, bool):
        return "true" if cell else "false"
    if isinstance(cell, float):
        # All digits a float is accurate to: 33.3333333333333, and 60 for 60.0.
        return format(Decimal(f"{cell:.15g}"), "f")
    # Dates are stored with a time, which is midnight if the file has none.
    text = str(cell)
    if _MIDNIGHT.fullmatch(text):
        text = text[:10]
    return text if len(text) <= MAX_CELL_LENGTH else f"{text[: MAX_CELL_LENGTH - 1]}…"


def result_table(answer: TabularAnswer) -> tuple[list[str], list[list[str]]]:
    """Return the header and the rows of the table that shows the result."""
    if answer.aggregation is None:
        rows = [[format_cell(row.get(name)) for name in answer.columns] for row in answer.rows]
        return list(answer.columns), rows
    name = _name_of(answer.aggregation)
    header, row = [name[0].upper() + name[1:]], [_value(answer)]
    if answer.aggregation.column is not None:
        header.append("Matching rows")
        row.append(str(answer.row_count))
    return header, [row]


def statement(answer: TabularAnswer) -> str:
    """Say what the result is, in one sentence."""
    if answer.scores:
        return "These are the rows closest in meaning to the question."
    if answer.aggregation is None:
        if not answer.row_count:
            return "No rows match."
        return "1 row matches." if answer.row_count == 1 else f"{answer.row_count} rows match."
    if answer.value is None:
        return f"There is no {_name_of(answer.aggregation)}, because no matching row has a number."
    return f"The {_name_of(answer.aggregation)} is {_value(answer)}."


def remarks(answer: TabularAnswer) -> list[str]:
    """Return what a reader must know to judge the result: how it came about and its limits."""
    if answer.scores:
        return [
            "These rows were found by similar meaning, best match first. Some may not fit the "
            "question, and there may be others that do."
        ]
    if answer.filters:
        found = [f"Conditions applied: {'; '.join(map(describe_filter, answer.filters))}."]
    else:
        found = ["No conditions were applied: all rows of the table were used."]
    if answer.aggregation is not None and answer.skipped_cells:
        cells = "1 cell" if answer.skipped_cells == 1 else f"{answer.skipped_cells} cells"
        found.append(f"Left out, because not a number: {cells} of {answer.aggregation.column}.")
    if answer.aggregation is None and answer.row_count and answer.row_count > len(answer.rows):
        found.append(f"Only the first {len(answer.rows)} of {answer.row_count} rows are shown.")
    return found


def describe_filter(row_filter: RowFilter) -> str:
    value = row_filter.value
    if value is None:
        is_blank = row_filter.operator is FilterOperator.EQ
        return f"{row_filter.column} is {'' if is_blank else 'not '}blank"
    text = json.dumps(value, ensure_ascii=False) if isinstance(value, str) else format_cell(value)
    return f"{row_filter.column} {_OPERATORS[row_filter.operator]} {text}"


def _name_of(aggregation: Aggregation) -> str:
    if aggregation.function is not AggregateFunction.COUNT:
        return f"{_FUNCTIONS[aggregation.function]} of {aggregation.column}"
    if aggregation.column is None:
        return "number of rows"
    return f"number of rows with a value in {aggregation.column}"


def _value(answer: TabularAnswer) -> str:
    return "none" if answer.value is None else format_cell(answer.value)
