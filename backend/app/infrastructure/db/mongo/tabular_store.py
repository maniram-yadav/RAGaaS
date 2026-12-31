"""`MongoTabularStore` — `ITabularStore` on MongoDB: one document per row.

Self-registers under `"mongo"` in `app.core.repository_factory`. Needs MongoDB 5
or later (`$getField`).

Column names and values come from users' files and questions, so they must never
be read as operators or paths. Column names get a prefix, because `$ref` has a
meaning in BSON, and are looked up with `$getField`, which doesn't split a name
at its dots. Filter values are wrapped in `$literal`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from decimal import Decimal
from itertools import islice
from typing import Any
from uuid import UUID

from bson.decimal128 import Decimal128
from bson.int64 import Int64
from pymongo import ASCENDING

from app.core.repository_factory import register_tabular_store
from app.domain.processing.tabular_store import (
    AggregateFunction,
    Aggregation,
    FilterOperator,
    ITabularStore,
    RowFilter,
)
from app.infrastructure.db.mongo.connection import (
    TABULAR_ROWS,
    MongoConnection,
    get_mongo_connection,
)
from app.infrastructure.db.mongo.record_sets import RecordSets

#: Rows sent per insert. Bounds the memory used, not the size of a table.
INSERT_BATCH_SIZE = 2_000

_KEY_PREFIX = "_"
_INT64 = range(-(2**63), 2**63)
#: What a `Decimal128` can hold.
_MAX_DIGITS = 34

Expression = dict[str, Any]


class MongoTabularStore(ITabularStore):
    """Motor implementation of `ITabularStore`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection
        self._sets = RecordSets(connection, TABULAR_ROWS)

    async def store_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        rows: Iterable[Mapping[str, Any]],
    ) -> None:
        """See the interface.

        Raises `ValueError` for a whole number of more than 34 digits, which
        MongoDB can't store exactly.
        """
        await self._sets.replace(document_id, org_id, table_name, _batches(rows))

    async def query_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        filters: Sequence[RowFilter] = (),
        aggregation: Aggregation | None = None,
    ) -> list[dict[str, Any]]:
        async def load(run: UUID) -> list[dict[str, Any]]:
            rows = await self._connection.collection(TABULAR_ROWS)
            match: dict[str, Any] = {"document_id": document_id, "run": run}
            if filters:
                match["$expr"] = {"$and": [_condition(row_filter) for row_filter in filters]}
            if aggregation is None:
                found = rows.find(match, {"_id": 0, "data": 1}).sort("row_index", ASCENDING)
                return [_decode_row(record["data"]) async for record in found]
            groups = rows.aggregate([{"$match": match}, {"$group": _group(aggregation)}])
            return await groups.to_list(length=None)

        result = await self._sets.read(document_id, org_id, table_name, load) or []
        if aggregation is None:
            return result
        # There is no group at all if no row matches.
        return [{aggregation.function.value: _aggregated(aggregation, next(iter(result), None))}]

    async def get_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        row_indexes: Collection[int],
    ) -> dict[int, dict[str, Any]]:
        async def load(run: UUID) -> dict[int, dict[str, Any]]:
            rows = await self._connection.collection(TABULAR_ROWS)
            found = rows.find(
                {"document_id": document_id, "run": run, "row_index": {"$in": list(row_indexes)}}
            )
            return {record["row_index"]: _decode_row(record["data"]) async for record in found}

        return await self._sets.read(document_id, org_id, table_name, load) or {}


def _batches(rows: Iterable[Mapping[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    remaining = enumerate(rows)
    while batch := list(islice(remaining, INSERT_BATCH_SIZE)):
        yield [
            {
                "row_index": index,
                "data": {_KEY_PREFIX + name: _encode_cell(cell) for name, cell in row.items()},
            }
            for index, row in batch
        ]


def _decode_row(data: Mapping[str, Any]) -> dict[str, Any]:
    return {key.removeprefix(_KEY_PREFIX): _decode(cell) for key, cell in data.items()}


def _encode_cell(cell: Any) -> Any:
    if isinstance(cell, int) and cell not in _INT64 and abs(cell) >= 10**_MAX_DIGITS:
        raise ValueError(f"A whole number can't have more than {_MAX_DIGITS} digits")
    return _encode(cell)


def _encode(value: Any) -> Any:
    """`value` as BSON, with numbers that are compared and added exactly.

    A float is stored as the decimal it is written as, so that 0.1 + 0.2 is 0.3.
    A whole number beyond 64 bits is a decimal too, without decimal places. To
    tell them apart, a float never has the exponent 0. `_decode` relies on this.
    """
    if isinstance(value, float):
        number = Decimal(float.__repr__(value))
        sign, digits, exponent = number.as_tuple()
        if exponent == 0:
            number = Decimal((sign, (*digits, 0), -1))
        return Decimal128(number)
    if isinstance(value, int) and value not in _INT64:
        return Decimal128(Decimal(value))
    return value


def _decode(value: Any) -> Any:
    if isinstance(value, Int64):
        return int(value)
    if isinstance(value, Decimal128):
        number = value.to_decimal()
        return int(number) if number.as_tuple().exponent == 0 else float(number)
    return value


def _cell(column: str) -> Expression:
    """The cell; `null` if blank or no such column."""
    field = {"$getField": {"field": {"$literal": _KEY_PREFIX + column}, "input": "$data"}}
    return {"$ifNull": [field, None]}


_ORDERINGS: dict[FilterOperator, str] = {
    FilterOperator.LT: "$lt",
    FilterOperator.LTE: "$lte",
    FilterOperator.GT: "$gt",
    FilterOperator.GTE: "$gte",
}


def _condition(row_filter: RowFilter) -> Expression:
    cell = _cell(row_filter.column)
    value = {"$literal": _encode(row_filter.value)}
    ordering = _ORDERINGS.get(row_filter.operator)
    if ordering is None:
        # Values are equal if their kinds are, and numbers by value: 10 = 10.0.
        return {"$eq" if row_filter.operator is FilterOperator.EQ else "$ne": [cell, value]}
    # Every text is "greater" than every number, so the kind is checked too. Text
    # is compared by code point.
    same_kind: Expression = (
        {"$eq": [{"$type": cell}, "string"]}
        if isinstance(row_filter.value, str)
        else {"$isNumber": cell}
    )
    return {"$and": [same_kind, {ordering: [cell, value]}]}


def _group(aggregation: Aggregation) -> Expression:
    """A single group with the `count` of cells or rows, and the `sum` of numbers."""
    if aggregation.column is None:
        return {"_id": None, "count": {"$sum": 1}}
    cell = _cell(aggregation.column)
    if aggregation.function is AggregateFunction.COUNT:
        return {"_id": None, "count": {"$sum": {"$cond": [{"$ne": [cell, None]}, 1, 0]}}}
    is_number = {"$isNumber": cell}
    return {
        "_id": None,
        "count": {"$sum": {"$cond": [is_number, 1, 0]}},
        # Whole numbers too, because a sum beyond 64 bits would become a double.
        "sum": {"$sum": {"$cond": [is_number, {"$toDecimal": cell}, None]}},
    }


def _sum(count: int, total: Decimal | None) -> int | float | None:
    """The sum is an `int` if all cells are whole numbers, as for Postgres."""
    if not count or total is None:
        return None
    exponent = total.as_tuple().exponent
    return int(total) if isinstance(exponent, int) and exponent >= 0 else float(total)


def _avg(count: int, total: Decimal | None) -> float | None:
    return float(total / count) if count and total is not None else None


_RESULTS: dict[AggregateFunction, Callable[[int, Decimal | None], int | float | None]] = {
    AggregateFunction.SUM: _sum,
    AggregateFunction.AVG: _avg,
    AggregateFunction.COUNT: lambda count, _: count,
}


def _aggregated(aggregation: Aggregation, group: Mapping[str, Any] | None) -> int | float | None:
    count = 0 if group is None else int(group["count"])
    total = group["sum"].to_decimal() if count and group and "sum" in group else None
    return _RESULTS[aggregation.function](count, total)


@register_tabular_store("mongo")
def _build_mongo_tabular_store() -> ITabularStore:
    """Registry builder used by `RepositoryFactory.get_tabular_store()`."""
    return MongoTabularStore(get_mongo_connection())
