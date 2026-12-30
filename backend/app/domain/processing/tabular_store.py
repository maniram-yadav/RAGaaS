"""`ITabularStore` — the rows of spreadsheets, and how they are queried (plan §4.2).

`Document.schema_json` only describes a table with a few samples; the store
holds every row, so that questions about the data itself can be answered.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any
from uuid import UUID


class FilterOperator(str, Enum):
    """How a `RowFilter` compares a cell with its value."""

    EQ = "eq"
    NE = "ne"
    LT = "lt"
    LTE = "lte"
    GT = "gt"
    GTE = "gte"


@dataclass(frozen=True, slots=True)
class RowFilter:
    """A condition on one column.

    Values are compared by kind: the number 5 never matches the text "5". Text
    is case-sensitive. Dates and times are stored as ISO strings, so compare
    them with ISO strings: March 2024 is `GTE "2024-03-01"` and `LT "2024-04-01"`.

    `EQ None` matches blank cells. `NE` matches every row that `EQ` doesn't,
    blanks included. The other operators never match a blank cell. A column that
    the table doesn't have counts as blank in every row.
    """

    column: str
    operator: FilterOperator
    value: str | int | float | bool | None

    def __post_init__(self) -> None:
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError("A filter value must be a finite number")
        if self.operator not in (FilterOperator.EQ, FilterOperator.NE) and (
            self.value is None or isinstance(self.value, bool)
        ):
            raise ValueError(f"{self.operator.value!r} needs a number or text to compare with")


class AggregateFunction(str, Enum):
    """What an `Aggregation` computes."""

    SUM = "sum"
    AVG = "avg"
    COUNT = "count"


@dataclass(frozen=True, slots=True)
class Aggregation:
    """One value computed over all matching rows.

    `SUM` and `AVG` use the numbers in `column` and skip all other cells. `COUNT`
    counts the non-blank cells of `column`, or all rows if it is `None`.
    """

    function: AggregateFunction
    column: str | None = None

    def __post_init__(self) -> None:
        if self.column is None and self.function is not AggregateFunction.COUNT:
            raise ValueError(f"{self.function.value!r} needs a column")


class ITabularStore(ABC):
    """Persistence contract for the rows of a document's tables.

    A table is identified by the `name` it has in `Document.schema_json`: the
    sheet of a workbook, or `None` for a CSV file. All methods are scoped by
    `org_id`; another org's document behaves exactly like one that doesn't
    exist. Deleting a document deletes its rows.
    """

    @abstractmethod
    async def store_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        rows: Iterable[Mapping[str, Any]],
    ) -> None:
        """Store `rows` as the table's only ones, replacing all earlier ones.

        The replacement is atomic: if it fails, the earlier rows remain.
        Repeating it is safe. Other tables of the document are left alone.

        Args:
            document_id: The document the table belongs to.
            org_id: The org owning the document.
            table_name: The table, as named in the schema.
            rows: Column name -> JSON value, as `TabularTable.rows()` yields
                them. Read once and in batches, so a generator is fine.

        Raises:
            app.domain.ingestion.errors.DocumentNotFoundError: if `org_id` has
                no document `document_id`, or it is being deleted.
        """

    @abstractmethod
    async def query_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        filters: Sequence[RowFilter] = (),
        aggregation: Aggregation | None = None,
    ) -> list[dict[str, Any]]:
        """Return the rows matching all `filters`, or one value computed from them.

        Without an `aggregation`, the rows are in the order of the file. The
        order of the keys within a row is not kept; the schema has it.

        With one, the result is a single row whose key is the function:
        `[{"sum": 12.5}]`. `sum` and `avg` are `None` if there is no number to
        use, and `count` is 0 if nothing matches.

        If `org_id` has no such document or table, there are no matching rows.
        """

    @abstractmethod
    async def get_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        row_indexes: Collection[int],
    ) -> dict[int, dict[str, Any]]:
        """Return the rows at the given positions, by position.

        A position counts from 0 in the order of the file, which is the order of
        `query_rows` without filters. Positions without a row are left out, so
        the result is empty if `org_id` has no such document or table.
        """
