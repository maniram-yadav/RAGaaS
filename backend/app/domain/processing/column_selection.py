"""`ColumnSelectionStrategy` — which columns of a spreadsheet answer a question (plan §4.2).

`FallbackColumnSelector` combines strategies: the deterministic
`EmbeddingMatchColumnSelector` first, and `LLMFunctionCallColumnSelector` for
the questions it is not confident about (plan §15).
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from app.domain.ingestion.entities import Document
from app.domain.processing.column_profile import ITabularProfileRepository, TabularColumnProfile
from app.domain.processing.errors import ColumnSelectionError
from app.domain.processing.tabular_store import Aggregation

logger = logging.getLogger(__name__)

#: A selection below this is a low-confidence pick. It separates the kinds of
#: evidence `EmbeddingMatchColumnSelector` knows; it was not tuned on real questions.
MIN_CONFIDENCE = 0.7

_MAX_LOGGED_COLUMNS = 100
_MAX_LOGGED_TEXT = 500


class AnswerMode(str, Enum):
    """How a question about a table is to be answered."""

    #: Look up, filter or compute over rows (STORY-031).
    ANALYTICAL = "analytical"
    #: Search the text of the rows by meaning (STORY-032).
    DESCRIPTIVE = "descriptive"


@dataclass(frozen=True, slots=True)
class ColumnSelection:
    """The table and columns that answer a question.

    `columns` are all columns the question needs, in the order of the table:
    those it asks for and those it filters or groups by. They are only empty if
    all rows are counted. Which rows to filter for is not part of the selection.

    `aggregation` is `None` if the question asks for none, or for one that
    `Aggregation` can't express, such as a maximum. `confidence` is between 0
    and 1; it is a score to compare with `MIN_CONFIDENCE`, not a probability.
    """

    # The sheet of a workbook; `None` for a CSV file.
    table_name: str | None
    columns: tuple[str, ...]
    mode: AnswerMode
    aggregation: Aggregation | None
    confidence: float
    #: The file the table is in, if the columns of several files were compared.
    #: Its name in a question then isn't taken for a condition.
    file_name: str | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.confidence <= 1:
            raise ValueError("The confidence must be between 0 and 1")
        if self.aggregation is None:
            if not self.columns:
                raise ValueError("A selection without an aggregation needs a column")
            return
        if self.mode is not AnswerMode.ANALYTICAL:
            raise ValueError("Only an analytical question has an aggregation")
        if self.aggregation.column is not None and self.aggregation.column not in self.columns:
            raise ValueError("The aggregated column must be one of the selected columns")


class ColumnSelectionStrategy(ABC):
    """Strategy interface for choosing the table and columns that answer a question."""

    @abstractmethod
    async def select(
        self, question: str, profiles: Sequence[TabularColumnProfile]
    ) -> ColumnSelection | None:
        """Return the selection for `question`, or `None` if no column seems to answer it.

        It only ever names a table and columns that are in `profiles`, all from
        one table.

        Args:
            question: The user's question.
            profiles: All columns to choose from, see `load_column_profiles`. If
                they are from several documents, their table names must be unique.

        Raises:
            ColumnSelectionError: if the strategy can't give an answer.
        """


class FallbackColumnSelector(ColumnSelectionStrategy):
    """Asks each strategy in turn until one is confident (Chain of Responsibility).

    If none is, the last one that gave an answer decides, so order them from
    cheapest to most capable. A caller can recognize such a pick by its confidence.

    Whenever the first strategy isn't confident, one warning is logged with
    everything needed to review the pick. It contains the user's question.
    """

    def __init__(
        self,
        strategies: Sequence[ColumnSelectionStrategy],
        min_confidence: float = MIN_CONFIDENCE,
    ) -> None:
        if not strategies:
            raise ValueError("At least one strategy is needed")
        self._strategies = tuple(strategies)
        self._min_confidence = min_confidence

    async def select(
        self, question: str, profiles: Sequence[TabularColumnProfile]
    ) -> ColumnSelection | None:
        if not profiles:
            return None
        attempts: list[dict[str, Any]] = []
        chosen: ColumnSelection | None = None
        error: ColumnSelectionError | None = None
        for strategy in self._strategies:
            attempt: dict[str, Any] = {"strategy": type(strategy).__name__}
            attempts.append(attempt)
            try:
                chosen = await strategy.select(question, profiles)
            except ColumnSelectionError as exc:
                error = exc
                attempt["error"] = str(exc)
                continue
            attempt["selection"] = _loggable(chosen)
            if chosen is not None and chosen.confidence >= self._min_confidence:
                break

        confident = chosen is not None and chosen.confidence >= self._min_confidence
        if len(attempts) > 1 or not confident:
            _log_for_review(question, profiles, attempts, chosen, confident)
        if chosen is None and error is not None:
            # "Nothing matches" would hide that a strategy never got to look.
            raise error
        return chosen


async def load_column_profiles(
    document: Document, repository: ITabularProfileRepository
) -> list[TabularColumnProfile]:
    """Return the document's columns to select from.

    A `ready` spreadsheet has no stored profiles while profiling is pending or
    if it failed. Its columns are then taken from its schema with a blank
    description, so that they can still be matched by name and samples. The
    list is empty if the document has no schema either.
    """
    profiles = await repository.get_by_document(document.id, document.org_id)
    if profiles or document.schema_json is None:
        return profiles
    logger.warning("Document %s has no column profiles, using its schema", document.id)
    return [
        TabularColumnProfile(
            document_id=document.id,
            table_name=table["name"],
            column_name=column["name"],
            dtype=column["dtype"],
            description="",
            sample_values=column["sample_values"],
        )
        for table in document.schema_json["tables"]
        for column in table["columns"]
    ]


def document_id_of(
    profiles: Sequence[TabularColumnProfile], chosen: ColumnSelection | None = None
) -> str | None:
    """Return the document `chosen` is from, for a log. `None` if there are several."""
    ids = {
        str(profile.document_id)
        for profile in profiles
        if chosen is None or profile.table_name == chosen.table_name
    }
    return ids.pop() if len(ids) == 1 else None


def group_by_table(
    profiles: Sequence[TabularColumnProfile],
) -> dict[str | None, list[TabularColumnProfile]]:
    """Return the columns of each table, keeping the order of both."""
    tables: dict[str | None, list[TabularColumnProfile]] = {}
    for profile in profiles:
        tables.setdefault(profile.table_name, []).append(profile)
    return tables


def _log_for_review(
    question: str,
    profiles: Sequence[TabularColumnProfile],
    attempts: list[dict[str, Any]],
    chosen: ColumnSelection | None,
    confident: bool,
) -> None:
    details = {
        "document_id": document_id_of(profiles, chosen),
        "question": question[:_MAX_LOGGED_TEXT],
        "attempts": attempts,
        "chosen": _loggable(chosen),
        "confident": confident,
        "column_count": len(profiles),
        "columns": [
            {
                "table": profile.table_name,
                "column": profile.column_name[:_MAX_LOGGED_TEXT],
                "dtype": profile.dtype,
                "description": profile.description[:_MAX_LOGGED_TEXT],
            }
            for profile in profiles[:_MAX_LOGGED_COLUMNS]
        ],
    }
    # JSON keeps a question with line breaks from forging log lines.
    logger.warning("Low-confidence column selection: %s", json.dumps(details, ensure_ascii=True))


def _loggable(selection: ColumnSelection | None) -> dict[str, Any] | None:
    if selection is None:
        return None
    aggregation = selection.aggregation
    return {
        "table": selection.table_name,
        "columns": list(selection.columns),
        "mode": selection.mode.value,
        "aggregation": aggregation
        and {"function": aggregation.function.value, "column": aggregation.column},
        "confidence": round(selection.confidence, 3),
    }
