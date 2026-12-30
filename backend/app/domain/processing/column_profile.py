"""`TabularColumnProfile` and its repository interface (plan §4.2/§6).

A profile describes one column of a spreadsheet, so that a question can later
be matched to the columns that answer it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4


@dataclass(slots=True)
class TabularColumnProfile:
    """One column of one table of a document.

    `table_name`, `column_name`, `dtype` and `sample_values` are the values
    from `Document.schema_json`, unchanged. Column names are only unique within
    a table, so a column is identified by `table_name` and `column_name`.
    """

    document_id: UUID
    # The sheet of a workbook; `None` for a CSV file.
    table_name: str | None
    column_name: str
    dtype: str
    description: str
    sample_values: list[Any]
    id: UUID = field(default_factory=uuid4)


class ITabularProfileRepository(ABC):
    """Persistence contract for the column profiles of a document.

    Both methods are scoped by `org_id`; another org's document behaves exactly
    like one that doesn't exist. Deleting a document deletes its profiles.
    """

    @abstractmethod
    async def bulk_create(
        self, document_id: UUID, org_id: str, profiles: Sequence[TabularColumnProfile]
    ) -> None:
        """Store `profiles` as the document's only ones, replacing all earlier ones.

        The replacement is atomic: if it fails, the earlier profiles remain.
        Repeating it is safe, and an empty `profiles` removes them all.

        Raises:
            ValueError: if a profile belongs to another document.
            app.domain.ingestion.errors.DocumentNotFoundError: if `org_id` has
                no document `document_id`, or it is being deleted.
        """

    @abstractmethod
    async def get_by_document(
        self, document_id: UUID, org_id: str
    ) -> list[TabularColumnProfile]:
        """Return the document's profiles in the order given to `bulk_create`.

        The list is empty if `org_id` has no such document.
        """
