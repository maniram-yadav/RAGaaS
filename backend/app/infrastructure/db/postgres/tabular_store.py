"""`PostgresTabularStore` — the first `ITabularStore`: one JSONB object per row.

Self-registers under `"postgres"` in `app.core.repository_factory`.

Column names and filter values come from users' files and questions. They are
only ever sent as bound parameters, never written into the SQL.
"""

from __future__ import annotations

import operator
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from decimal import Decimal
from itertools import islice
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Numeric,
    Text,
    and_,
    case,
    cast,
    delete,
    func,
    insert,
    literal,
    not_,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_tabular_store
from app.domain.ingestion.entities import DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.processing.tabular_store import (
    AggregateFunction,
    Aggregation,
    FilterOperator,
    ITabularStore,
    RowFilter,
)
from app.infrastructure.db.postgres.models import DocumentModel, TabularRowModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker

#: Rows sent per INSERT. Bounds the memory used, not the size of a table.
INSERT_BATCH_SIZE = 2_000


class PostgresTabularStore(ITabularStore):
    """SQLAlchemy 2.0 async implementation of `ITabularStore` (Postgres)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def store_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        rows: Iterable[Mapping[str, Any]],
    ) -> None:
        remaining = enumerate(rows)
        async with self._sessionmaker() as session:
            # Two runs of a redelivered task replace the rows one after the other.
            await session.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(str(document_id), 0)))
            )
            await _check_document(session, document_id, org_id)
            await session.execute(
                delete(TabularRowModel).where(
                    TabularRowModel.document_id == document_id,
                    TabularRowModel.table_name.is_not_distinct_from(table_name),
                )
            )
            while batch := list(islice(remaining, INSERT_BATCH_SIZE)):
                await session.execute(
                    insert(TabularRowModel),
                    [
                        {
                            "document_id": document_id,
                            "table_name": table_name,
                            "row_index": index,
                            "data": dict(row),
                        }
                        for index, row in batch
                    ],
                )
                await _check_document(session, document_id, org_id)
            await session.commit()

    async def query_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        filters: Sequence[RowFilter] = (),
        aggregation: Aggregation | None = None,
    ) -> list[dict[str, Any]]:
        result = TabularRowModel.data if aggregation is None else _aggregate(aggregation)
        statement = (
            select(result)
            .select_from(TabularRowModel)
            .join(DocumentModel, DocumentModel.id == TabularRowModel.document_id)
            .where(
                TabularRowModel.document_id == document_id,
                TabularRowModel.table_name.is_not_distinct_from(table_name),
                DocumentModel.org_id == org_id,
                *map(_condition, filters),
            )
        )
        if aggregation is None:
            statement = statement.order_by(TabularRowModel.row_index)
        async with self._sessionmaker() as session:
            values = list(await session.scalars(statement))
        if aggregation is None:
            return values
        return [{aggregation.function.value: _to_number(value)} for value in values]

    async def get_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        row_indexes: Collection[int],
    ) -> dict[int, dict[str, Any]]:
        statement = (
            select(TabularRowModel.row_index, TabularRowModel.data)
            .join(DocumentModel, DocumentModel.id == TabularRowModel.document_id)
            .where(
                TabularRowModel.document_id == document_id,
                TabularRowModel.table_name.is_not_distinct_from(table_name),
                TabularRowModel.row_index.in_(row_indexes),
                DocumentModel.org_id == org_id,
            )
        )
        async with self._sessionmaker() as session:
            return {index: data for index, data in await session.execute(statement)}


async def _check_document(session: AsyncSession, document_id: UUID, org_id: str) -> None:
    """Raise unless `org_id` has the document and it isn't being deleted.

    Storing a large table takes a while. This lock keeps the document's row from
    being deleted until the transaction ends, but unlike `FOR UPDATE` it lets a
    delete request mark the document `deleting` at once. Checking after every
    batch then ends the run early instead of making that request wait for it.
    """
    found = await session.scalar(
        select(DocumentModel.id)
        .where(
            DocumentModel.id == document_id,
            DocumentModel.org_id == org_id,
            DocumentModel.status != DocumentStatus.DELETING.value,
        )
        .with_for_update(read=True, key_share=True)
    )
    if found is None:
        raise DocumentNotFoundError(document_id)


def _text(column: str) -> ColumnElement[str]:
    """The cell as text without JSON quoting; `NULL` if blank or no such column."""
    return TabularRowModel.data.op("->>", return_type=Text())(literal(column, Text))


def _cell(column: str) -> ColumnElement[Any]:
    """The cell as JSON; JSON `null` if blank or no such column."""
    cell = TabularRowModel.data.op("->", return_type=JSONB())(literal(column, Text))
    return func.coalesce(cell, literal(JSONB.NULL, JSONB), type_=JSONB())


def _has_type(column: str, json_type: str) -> ColumnElement[bool]:
    return func.jsonb_typeof(_cell(column)) == json_type


_ORDERINGS: dict[FilterOperator, Callable[[Any, Any], ColumnElement[bool]]] = {
    FilterOperator.LT: operator.lt,
    FilterOperator.LTE: operator.le,
    FilterOperator.GT: operator.gt,
    FilterOperator.GTE: operator.ge,
}


def _condition(row_filter: RowFilter) -> ColumnElement[bool]:
    column, value = row_filter.column, row_filter.value
    compare = _ORDERINGS.get(row_filter.operator)
    if compare is None:
        # JSON values are equal if their types are, and numbers by value: 10 = 10.0.
        equal = _cell(column) == literal(JSONB.NULL if value is None else value, JSONB)
        return equal if row_filter.operator is FilterOperator.EQ else not_(equal)
    if isinstance(value, str):
        # By code point: the database's own collation may ignore punctuation.
        ordered = compare(_text(column).collate("C"), literal(value, Text))
        return and_(_has_type(column, "string"), ordered)
    return and_(_has_type(column, "number"), compare(_cell(column), literal(value, JSONB)))


def _aggregate(aggregation: Aggregation) -> ColumnElement[Any]:
    if aggregation.column is None:
        return func.count()
    if aggregation.function is AggregateFunction.COUNT:
        return func.count(_text(aggregation.column))
    # `CASE` keeps Postgres from casting a text cell, which would be an error.
    number = case(
        (_has_type(aggregation.column, "number"), cast(_text(aggregation.column), Numeric))
    )
    return _AGGREGATES[aggregation.function](number)


_AGGREGATES: dict[AggregateFunction, Callable[[Any], ColumnElement[Any]]] = {
    AggregateFunction.SUM: func.sum,
    AggregateFunction.AVG: func.avg,
}


def _to_number(value: Decimal | int | None) -> int | float | None:
    """Postgres adds exactly and returns a `Decimal`; whole-number cells give an `int`."""
    if not isinstance(value, Decimal):
        return value
    exponent = value.as_tuple().exponent
    return int(value) if isinstance(exponent, int) and exponent >= 0 else float(value)


@register_tabular_store("postgres")
def _build_postgres_tabular_store() -> ITabularStore:
    """Registry builder used by `RepositoryFactory.get_tabular_store()`."""
    return PostgresTabularStore(get_postgres_sessionmaker())
