"""`TabularAnswerer` — how a question about a spreadsheet is answered (plan §4.2)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.domain.processing.column_profile import TabularColumnProfile
from app.domain.processing.column_selection import ColumnSelection
from app.domain.processing.tabular_store import Aggregation, RowFilter


@dataclass(frozen=True, slots=True)
class UnresolvedPart:
    """A part of the question that the answerer couldn't take into account."""

    #: The words of the question or the column concerned; `None` if it is the question as a whole.
    text: str | None
    #: Why, in a sentence that can be shown to the user.
    reason: str


@dataclass(frozen=True, slots=True)
class TabularAnswer:
    """What was found in one table, and exactly how.

    If anything is `unresolved` there is no result at all, because one that
    ignores part of the question would look like the answer. Always check
    `is_answered` first.
    """

    # The sheet of a workbook; `None` for a CSV file.
    table_name: str | None
    #: The columns used, in the order of the table. Empty if whole rows are counted.
    columns: tuple[str, ...]
    #: The conditions applied, all of which hold for the rows used.
    filters: tuple[RowFilter, ...] = ()
    unresolved: tuple[UnresolvedPart, ...] = ()
    #: How many rows matched. It can be more than `rows` holds.
    row_count: int | None = None
    #: The rows found, with only `columns`. Empty if a value was computed.
    rows: tuple[dict[str, Any], ...] = ()
    #: What `value` is, or `None` if the answer is `rows`.
    aggregation: Aggregation | None = None
    #: `None` for a sum or average if no matching row has a number.
    value: int | float | None = None
    #: Cells of the matching rows left out of a sum or average because they
    #: hold something other than a number. Blank cells are not included.
    skipped_cells: int = 0

    def __post_init__(self) -> None:
        if self.unresolved and (self.row_count is not None or self.rows or self.value is not None):
            raise ValueError("An answer with unresolved parts must not have a result")
        if not self.unresolved and self.row_count is None:
            raise ValueError("A result needs the number of rows it is based on")

    @property
    def is_answered(self) -> bool:
        return not self.unresolved


class TabularAnswerer(ABC):
    """Strategy interface for answering a question from the selected columns of a table."""

    @abstractmethod
    async def answer(
        self,
        question: str,
        document_id: UUID,
        org_id: str,
        selection: ColumnSelection,
        profiles: Sequence[TabularColumnProfile],
    ) -> TabularAnswer:
        """Answer `question` from the rows of the table that `selection` names.

        Args:
            question: The user's question.
            document_id: The document the table belongs to.
            org_id: The caller's org. Another org's document has no rows.
            selection: The table and columns, chosen from `profiles`.
            profiles: All columns of the document, see `load_column_profiles`.

        Raises:
            ValueError: if `selection` is for another kind of question, or names
                a table or column that isn't in `profiles`.
            TabularAnswerError: if the question can't be worked on, e.g. in an
                LLM outage.
        """
