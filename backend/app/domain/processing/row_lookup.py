"""`RowLookupAnswerer` — filter and compute over the rows of a table (plan §4.2).

The LLM only reads the conditions out of the question (`FilterExtractor`). They
are checked against the data here, and the result is computed without it.

Not re-exported by `app.domain.processing`, for the same reason as
`column_profiler`: it needs the generation domain, which imports that package.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pandas as pd

from app.domain.processing.column_profile import TabularColumnProfile
from app.domain.processing.column_selection import AnswerMode, ColumnSelection
from app.domain.processing.filter_extraction import Condition, FilterExtractor, PartialDate
from app.domain.processing.question_words import question_words, stems_of
from app.domain.processing.tabular_answer import (
    TabularAnswer,
    TabularAnswerer,
    UnresolvedPart,
    table_columns,
)
from app.domain.processing.tabular_store import (
    AggregateFunction,
    Aggregation,
    FilterOperator,
    ITabularStore,
    RowFilter,
)

#: The most rows loaded into memory. `query_rows` has no limit of its own.
MAX_LOADED_ROWS = 50_000
#: The most rows returned; `TabularAnswer.row_count` has the full number.
MAX_RESULT_ROWS = 100


@dataclass(frozen=True, slots=True)
class _Table:
    """One stored table, queried on behalf of one org."""

    store: ITabularStore
    document_id: UUID
    org_id: str
    name: str | None

    async def rows(self, filters: Sequence[RowFilter] = ()) -> list[dict[str, Any]]:
        return await self.store.query_rows(self.document_id, self.org_id, self.name, filters)

    async def compute(self, aggregation: Aggregation, filters: Sequence[RowFilter] = ()) -> Any:
        ((value,),) = (
            row.values()
            for row in await self.store.query_rows(
                self.document_id, self.org_id, self.name, filters, aggregation
            )
        )
        return value

    async def count(self, filters: Sequence[RowFilter] = ()) -> int:
        return int(await self.compute(Aggregation(AggregateFunction.COUNT), filters))


class _Unanswerable(Exception):
    """Carries the parts of the question that rule out a result."""

    def __init__(self, *parts: UnresolvedPart) -> None:
        super().__init__()
        self.parts = parts


class RowLookupAnswerer(TabularAnswerer):
    """Answers analytical questions: a sum, average or count, or the matching rows.

    It returns no result if the question has a condition that can't become a
    filter, or asks for anything else, such as a maximum or a value per group.
    """

    def __init__(
        self,
        store: ITabularStore,
        filter_extractor: FilterExtractor,
        max_loaded_rows: int = MAX_LOADED_ROWS,
    ) -> None:
        self._store = store
        self._filter_extractor = filter_extractor
        self._max_loaded_rows = max_loaded_rows

    async def answer(
        self,
        question: str,
        document_id: UUID,
        org_id: str,
        selection: ColumnSelection,
        profiles: Sequence[TabularColumnProfile],
    ) -> TabularAnswer:
        if selection.mode is not AnswerMode.ANALYTICAL:
            raise ValueError("Only analytical questions can be answered by row lookup")
        all_columns = table_columns(selection, profiles)
        columns = [p for p in all_columns if p.column_name in selection.columns]

        extracted = await self._filter_extractor.extract(question, selection, columns)
        table = _Table(self._store, document_id, org_id, selection.table_name)
        filters: tuple[RowFilter, ...] = ()
        try:
            if extracted.unresolved:
                raise _Unanswerable(*extracted.unresolved)
            _check_columns_are_used(selection, extracted.conditions)
            total = await table.count()
            if not total:
                raise _Unanswerable(UnresolvedPart(None, "No rows are stored for this table."))
            is_small = total <= self._max_loaded_rows
            filters = await _to_filters(extracted.conditions, all_columns, table, is_small)
            row_count = total if is_small else await table.count(filters)
            if row_count <= self._max_loaded_rows:
                answer = _compute(await table.rows(filters), selection, filters)
            else:
                answer = await _compute_in_store(table, selection, columns, filters, row_count)
            return replace(
                answer, source_columns=_source_columns(question, selection, extracted.conditions)
            )
        except _Unanswerable as exc:
            return TabularAnswer(
                table_name=selection.table_name,
                columns=selection.columns,
                filters=filters,
                unresolved=exc.parts,
                aggregation=selection.aggregation,
            )


def _check_columns_are_used(selection: ColumnSelection, conditions: Sequence[Condition]) -> None:
    """A selected column that isn't used is a group, a second value or a missed condition."""
    if selection.aggregation is None:
        return
    used = {selection.aggregation.column, *(condition.column for condition in conditions)}
    unused = [column for column in selection.columns if column not in used]
    if unused:
        raise _Unanswerable(
            *(
                UnresolvedPart(
                    column,
                    "The question seems to involve this column, but it is neither computed nor "
                    "filtered. Values per group and several values at once are not supported.",
                )
                for column in unused
            )
        )


def _source_columns(
    question: str, selection: ColumnSelection, conditions: Sequence[Condition]
) -> tuple[str, ...]:
    """Return the columns the result comes from, without those only used as a condition.

    The selection doesn't say which those are. A column with a condition is also
    asked for if the question names it outside of its conditions, as in "list the
    region and revenue of orders in North".
    """
    if selection.aggregation is not None:
        column = selection.aggregation.column
        return () if column is None else (column,)

    words = [word.stem for word in question_words(question)]
    for condition in conditions:
        _blank_out(words, [word.stem for word in question_words(condition.text)])
    names = {column: stems_of(column) for column in selection.columns}
    # Longest first, so that "order date" doesn't name a column "Date" as well.
    longest_first = sorted(names, key=lambda column: len(names[column]), reverse=True)
    named = {column for column in longest_first if _blank_out(words, names[column])}
    # The last word says what a column holds: "dates" asks for "Order Date".
    named |= {column for column, stems in names.items() if stems and stems[-1] in words}
    filtered = {condition.column for condition in conditions}
    return tuple(c for c in selection.columns if c not in filtered or c in named)


def _blank_out(words: list[str], wanted: Sequence[str]) -> bool:
    """Replace every occurrence of `wanted` in `words` by blanks; returns whether there was one."""
    size = len(wanted)
    found = False
    for start in range(len(words) - size + 1 if size else 0):
        if words[start : start + size] == list(wanted):
            words[start : start + size] = [""] * size
            found = True
    return found


# --- Conditions to filters ----------------------------------------------------


async def _to_filters(
    conditions: Sequence[Condition],
    all_columns: Sequence[TabularColumnProfile],
    table: _Table,
    is_small: bool,
) -> tuple[RowFilter, ...]:
    """Turn the conditions into filters, using the data to settle what they leave open.

    Raises:
        _Unanswerable: if a condition doesn't fit the data.
    """
    text_columns = {c.column_name for c in all_columns if c.dtype in ("string", "mixed")}
    needs_data = text_columns or any(
        isinstance(c.value, PartialDate) and c.value.year is None for c in conditions
    )
    rows = await table.rows() if conditions and needs_data and is_small else None

    filters: list[RowFilter] = []
    problems = _find_unused_values(conditions, text_columns, rows or ())
    for condition in conditions:
        same_column = [c for c in conditions if c.column == condition.column]
        cells = None if rows is None else [row.get(condition.column) for row in rows]
        try:
            if isinstance(condition.value, PartialDate):
                filters += _date_filters(condition, same_column, cells)
            elif condition.column in text_columns and condition.value is not None:
                filters.append(await _text_filter(condition, cells, table))
            else:
                filters.append(
                    RowFilter(condition.column, condition.operator, condition.value)
                )
        except _Unanswerable as exc:
            problems += exc.parts
    if problems:
        raise _Unanswerable(*problems)
    return tuple(filters)


async def _text_filter(
    condition: Condition, cells: Sequence[Any] | None, table: _Table
) -> RowFilter:
    """Use the spelling of the data, since the store distinguishes "north" from "North"."""
    value = str(condition.value)
    if cells is None:
        # Too many rows to look at each value; the exact text must at least occur.
        exact = RowFilter(condition.column, FilterOperator.EQ, value)
        spellings = {value} if await table.count([exact]) else set()
    else:
        spellings = {
            cell
            for cell in cells
            if isinstance(cell, str) and _normalize(cell) == _normalize(value)
        }
    if not spellings:
        raise _Unanswerable(
            UnresolvedPart(condition.text, f"No cell of {condition.column!r} is {value!r}.")
        )
    if len(spellings) > 1:
        raise _Unanswerable(
            UnresolvedPart(
                condition.text,
                f"{condition.column!r} spells this in several ways, and accepting several values "
                "is not supported.",
            )
        )
    return RowFilter(condition.column, condition.operator, spellings.pop())


def _find_unused_values(
    conditions: Sequence[Condition], text_columns: set[str], rows: Sequence[dict[str, Any]]
) -> list[UnresolvedPart]:
    """Find conditions quoting a value of the table that no condition compares with.

    That is "in North and South" if only North became a condition. Case matters,
    or "in" would be Indiana.
    """
    cells = (row.get(name) for row in rows for name in text_columns)
    values = {cell for cell in cells if isinstance(cell, str)}
    explained = [_normalize(str(c.value)) for c in conditions if isinstance(c.value, str)]
    explained += [_normalize(c.column) for c in conditions]
    problems = []
    for condition in conditions:
        quote = f" {' '.join(condition.text.replace(',', ' ').split())} "
        if any(
            f" {value} " in quote and not any(_normalize(value) in text for text in explained)
            for value in values
        ):
            problems.append(
                UnresolvedPart(condition.text, "Not everything it says is part of a filter.")
            )
    return problems


def _date_filters(
    condition: Condition, same_column: Sequence[Condition], cells: Sequence[Any] | None
) -> list[RowFilter]:
    value = condition.value
    assert isinstance(value, PartialDate)
    year = value.year if value.year is not None else _find_year(condition, same_column, cells)
    try:
        start, end = value.period(year)
    except ValueError:
        raise _Unanswerable(UnresolvedPart(condition.text, f"{year} has no such day.")) from None
    bounds = {
        FilterOperator.EQ: [(FilterOperator.GTE, start), (FilterOperator.LT, end)],
        FilterOperator.LT: [(FilterOperator.LT, start)],
        FilterOperator.LTE: [(FilterOperator.LT, end)],
        FilterOperator.GT: [(FilterOperator.GTE, end)],
        FilterOperator.GTE: [(FilterOperator.GTE, start)],
    }[condition.operator]
    return [RowFilter(condition.column, op, bound.isoformat()) for op, bound in bounds]


def _find_year(
    condition: Condition, same_column: Sequence[Condition], cells: Sequence[Any] | None
) -> int:
    """Return the only year the question can mean, going by the dates in the column."""
    if cells is None:
        raise _Unanswerable(
            UnresolvedPart(condition.text, "The table is too large to tell which year is meant.")
        )
    days = {date.fromisoformat(cell[:10]) for cell in cells if isinstance(cell, str)}
    years = {day.year for day in days}
    if all(c.operator is FilterOperator.EQ for c in same_column):
        # "in March": years without a March can't be meant.
        years = {day.year for day in days if _is_in(day, condition.value)}
    if len(years) == 1:
        return years.pop()
    reason = (
        "The question doesn't say which year, and there are dates of "
        f"{', '.join(map(str, sorted(years)))}."
        if years
        else f"{condition.column!r} has no such date."
    )
    raise _Unanswerable(UnresolvedPart(condition.text, reason))


def _is_in(day: date, value: Any) -> bool:
    return (value.month is None or value.month == day.month) and (
        value.day is None or value.day == day.day
    )


def _normalize(text: str) -> str:
    return " ".join(text.casefold().split())


# --- The result ---------------------------------------------------------------


def _compute(
    rows: Sequence[dict[str, Any]], selection: ColumnSelection, filters: tuple[RowFilter, ...]
) -> TabularAnswer:
    # `object` keeps large integers exact, and `None` from becoming NaN.
    frame = pd.DataFrame(
        {name: pd.Series([row.get(name) for row in rows], dtype=object) for name in
         selection.columns}
    )
    aggregation = selection.aggregation
    value: int | float | None = None
    skipped_cells = 0
    if aggregation is not None:
        if aggregation.column is None:
            value = len(rows)
        else:
            cells = frame[aggregation.column].dropna()
            if aggregation.function is AggregateFunction.COUNT:
                value = len(cells)
            else:
                numbers = cells[cells.map(_is_number).astype(bool)]
                skipped_cells = len(cells) - len(numbers)
                value = _sum_or_average(numbers, aggregation.function)
    return TabularAnswer(
        table_name=selection.table_name,
        columns=selection.columns,
        filters=filters,
        row_count=len(rows),
        rows=tuple(frame.head(MAX_RESULT_ROWS).to_dict("records")) if aggregation is None else (),
        aggregation=aggregation,
        value=value,
        skipped_cells=skipped_cells,
    )


def _sum_or_average(numbers: pd.Series[Any], function: AggregateFunction) -> int | float | None:
    """Add as decimals, like the store: 0.1 + 0.2 is 0.3."""
    if numbers.empty:
        return None
    total = numbers.map(lambda number: Decimal(str(number))).sum()
    if function is AggregateFunction.AVG:
        return float(total / len(numbers))
    return int(total) if numbers.map(lambda number: isinstance(number, int)).all() else float(total)


def _is_number(cell: Any) -> bool:
    return isinstance(cell, int | float) and not isinstance(cell, bool)


async def _compute_in_store(
    table: _Table,
    selection: ColumnSelection,
    columns: Sequence[TabularColumnProfile],
    filters: tuple[RowFilter, ...],
    row_count: int,
) -> TabularAnswer:
    """Compute without loading the rows, if there are too many of them."""
    aggregation = selection.aggregation
    if aggregation is None:
        raise _Unanswerable(
            UnresolvedPart(None, f"{row_count} rows match, which are too many to list.")
        )
    if aggregation.function is not AggregateFunction.COUNT and any(
        column.column_name == aggregation.column and column.dtype not in ("integer", "float")
        for column in columns
    ):
        # The store skips cells that aren't numbers without saying so.
        raise _Unanswerable(
            UnresolvedPart(
                aggregation.column,
                f"Not all of its values are numbers, and {row_count} rows are too many to check.",
            )
        )
    return TabularAnswer(
        table_name=selection.table_name,
        columns=selection.columns,
        filters=filters,
        row_count=row_count,
        aggregation=aggregation,
        value=await table.compute(aggregation, filters),
    )
