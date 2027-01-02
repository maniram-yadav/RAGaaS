"""The contract of `ITabularStore`."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Iterator
from itertools import count
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.domain.ingestion import CsvLoader, DocumentNotFoundError, DocumentStatus, TabularTable
from app.domain.processing import (
    AggregateFunction,
    Aggregation,
    FilterOperator,
    ITabularStore,
    RowFilter,
)
from app.infrastructure.db.mongo.tabular_store import MongoTabularStore
from app.infrastructure.db.postgres.tabular_store import PostgresTabularStore
from tests.contract.backends import ORG, OTHER_ORG, Backend, OnMongo, OnPostgres
from tests.contract.framework import Contract

FIXTURES_DIR = Path(__file__).parents[1] / "unit/domain/ingestion/loaders/fixtures"
#: More than either store writes at once.
MANY = 5_001

EQ, NE, LT, LTE, GT, GTE = FilterOperator
SUM, AVG, COUNT = AggregateFunction

MIXED = [
    {"id": 0, "cell": 5},
    {"id": 1, "cell": 10.0},
    {"id": 2, "cell": "5"},
    {"id": 3, "cell": "Zoo"},
    {"id": 4, "cell": "apple"},
    {"id": 5, "cell": True},
    {"id": 6, "cell": None},
    {"id": 7, "cell": "2024-03-31T23:59:00"},
    {"id": 8, "cell": "2024-04-01T00:00:00"},
    {"id": 9, "cell": 0.1},
    {"id": 10, "cell": 10**20},
    {"id": 11, "cell": "Éclair"},
]
EVERY_ID = list(range(len(MIXED)))


def _csv_table(content: bytes) -> TabularTable:
    tables = CsvLoader().load(io.BytesIO(content), filename="sales.csv").tables
    assert tables is not None
    (table,) = tables
    return table


class TabularStoreContract(Contract):
    interface = ITabularStore

    @pytest.fixture
    def subject(self, backend: Backend) -> ITabularStore:
        return backend.rows

    @pytest.fixture
    async def document_id(self, backend: Backend) -> UUID:
        return (await backend.create_document()).id

    async def test_filtered_aggregations_over_the_sample_csv(
        self, backend: Backend, document_id: UUID
    ) -> None:
        table = _csv_table((FIXTURES_DIR / "sample.csv").read_bytes())
        await backend.rows.store_rows(document_id, ORG, table.name, table.rows())

        async def query(
            function: AggregateFunction, column: str | None, *filters: RowFilter
        ) -> Any:
            return await backend.rows.query_rows(
                document_id, ORG, None, filters, Aggregation(function, column)
            )

        desks = RowFilter("product", EQ, "Desk")
        in_stock = RowFilter("in_stock", EQ, True)
        sofas = RowFilter("product", EQ, "Sofa")
        assert await query(SUM, "price", in_stock) == [{"sum": 214.5}]
        assert await query(AVG, "price", in_stock) == [{"avg": 107.25}]
        assert await query(COUNT, "price", in_stock) == [{"count": 2}]
        assert await query(COUNT, None, in_stock) == [{"count": 3}]
        assert await query(SUM, "units", desks, in_stock) == [{"sum": 20}]
        assert await query(AVG, "units", RowFilter("price", LT, 100)) == [{"avg": 25.0}]
        assert await query(SUM, "units", sofas) == [{"sum": None}]
        assert await query(AVG, "units", sofas) == [{"avg": None}]
        assert await query(COUNT, None, sofas) == [{"count": 0}]

    async def test_every_row_is_stored_whole_and_in_order(
        self, backend: Backend, document_id: UUID
    ) -> None:
        rows = [{"id": n, "note": f"{n} " + "long " * 60} for n in range(MANY)]

        await backend.rows.store_rows(document_id, ORG, None, iter(rows))

        assert await backend.rows.query_rows(document_id, ORG, None) == rows
        assert await backend.rows.query_rows(
            document_id, ORG, None, aggregation=Aggregation(SUM, "id")
        ) == [{"sum": MANY * (MANY - 1) // 2}]

    async def test_values_keep_their_type(self, backend: Backend, document_id: UUID) -> None:
        row = {
            "Région": "Île-de-France",
            "int64": 9007199254740993,
            "largest int64": 2**63 - 1,
            "beyond int64": 2**63,
            "34 digits": -(10**34 - 1),
            "float": 0.1,
            "17 digits": 0.30000000000000004,
            "whole float": 2.0,
            "tiny": 5e-324,
            "true": True,
            "false": False,
            "blank": None,
            "code": "02134",
            "day": "2024-01-31T00:00:00",
            "empty text": "",
        }

        await backend.rows.store_rows(document_id, ORG, None, [row])
        (stored,) = await backend.rows.query_rows(document_id, ORG, None)

        assert stored == row
        assert {name: type(value) for name, value in stored.items()} == {
            name: type(value) for name, value in row.items()
        }

    async def test_large_floats_keep_their_value(
        self, backend: Backend, document_id: UUID
    ) -> None:
        # Postgres returns these as whole numbers, so only the value is compared.
        cells = [1e16, 1.2345678901234567e16, 1e22, 1.7976931348623157e308]
        await backend.rows.store_rows(document_id, ORG, None, [{"n": cell} for cell in cells])

        rows = await backend.rows.query_rows(document_id, ORG, None)

        assert [float(row["n"]) for row in rows] == cells

    @pytest.mark.parametrize(
        ("filters", "expected"),
        [
            ([RowFilter("cell", EQ, 5)], [0]),
            ([RowFilter("cell", EQ, 10)], [1]),
            ([RowFilter("cell", EQ, 0.1)], [9]),
            ([RowFilter("cell", EQ, 10**20)], [10]),
            ([RowFilter("cell", EQ, "5")], [2]),
            ([RowFilter("cell", EQ, True)], [5]),
            ([RowFilter("cell", EQ, 1)], []),
            ([RowFilter("cell", EQ, None)], [6]),
            ([RowFilter("cell", NE, None)], [n for n in EVERY_ID if n != 6]),
            ([RowFilter("cell", NE, 5)], [n for n in EVERY_ID if n != 0]),
            # 10 > 9 as numbers, though not as text.
            ([RowFilter("cell", GT, 9)], [1, 10]),
            ([RowFilter("cell", GTE, 5)], [0, 1, 10]),
            ([RowFilter("cell", LTE, 5.0)], [0, 9]),
            ([RowFilter("cell", LT, 0.1)], []),
            ([RowFilter("cell", LT, 10**40)], [0, 1, 9, 10]),
            # By code point: capitals first, accents last.
            ([RowFilter("cell", GTE, "Zoo")], [3, 4, 11]),
            ([RowFilter("cell", GTE, "2024-03-01"), RowFilter("cell", LT, "2024-04-01")], [7]),
            ([RowFilter("unknown", EQ, None)], EVERY_ID),
            ([RowFilter("unknown", NE, None)], []),
            ([RowFilter("unknown", NE, 5)], EVERY_ID),
            ([RowFilter("unknown", LT, 5)], []),
            ([RowFilter("unknown", GT, "a")], []),
        ],
    )
    async def test_filters_compare_values_of_the_same_kind(
        self, backend: Backend, document_id: UUID, filters: list[RowFilter], expected: list[int]
    ) -> None:
        await backend.rows.store_rows(document_id, ORG, None, MIXED)

        rows = await backend.rows.query_rows(document_id, ORG, None, filters)

        assert [row["id"] for row in rows] == expected

    @pytest.mark.parametrize(
        ("function", "column", "expected"),
        [
            (SUM, "cell", 10**20 + 15.1),
            (AVG, "cell", (10**20 + 15.1) / 4),
            (COUNT, "cell", 11),
            (COUNT, None, 12),
            (SUM, "unknown", None),
            (AVG, "unknown", None),
            (COUNT, "unknown", 0),
        ],
    )
    async def test_aggregations_skip_cells_that_are_not_numbers(
        self,
        backend: Backend,
        document_id: UUID,
        function: AggregateFunction,
        column: str | None,
        expected: Any,
    ) -> None:
        await backend.rows.store_rows(document_id, ORG, None, MIXED)

        assert await backend.rows.query_rows(
            document_id, ORG, None, aggregation=Aggregation(function, column)
        ) == [{function.value: expected}]

    @pytest.mark.parametrize(
        ("cells", "total"),
        [
            ([1000, 2000], 3000),
            ([0.1, 0.2], 0.3),
            ([0.1] * 1000, 100.0),
            ([0.30000000000000004], 0.30000000000000004),
            ([2.0, 3], 5.0),
            ([-5, 5], 0),
            ([10**30], 10**30),
            ([2**63 - 1] * 3, 3 * (2**63 - 1)),
        ],
    )
    async def test_sums_are_exact_and_keep_whole_numbers(
        self, backend: Backend, document_id: UUID, cells: list[Any], total: Any
    ) -> None:
        await backend.rows.store_rows(document_id, ORG, None, [{"n": cell} for cell in cells])

        (row,) = await backend.rows.query_rows(
            document_id, ORG, None, aggregation=Aggregation(SUM, "n")
        )

        assert (row["sum"], type(row["sum"])) == (total, type(total))

    @pytest.mark.parametrize(
        "hostile",
        [
            "x' OR '1'='1",
            "\"; DROP TABLE tabular_rows; --",
            ":n %s $1",
            "$ref",
            "$$ROOT",
            "net.price",
            ".",
            "",
        ],
    )
    async def test_names_and_values_from_users_are_only_data(
        self, backend: Backend, document_id: UUID, hostile: str
    ) -> None:
        rows = [{hostile: hostile, "$id": 1}, {hostile: 2, "$id": 2}]
        await backend.rows.store_rows(document_id, ORG, hostile, rows)
        filters = [RowFilter(hostile, EQ, hostile), RowFilter(hostile, GTE, hostile)]

        assert await backend.rows.query_rows(document_id, ORG, hostile) == rows
        assert await backend.rows.query_rows(document_id, ORG, hostile, filters) == rows[:1]
        assert await backend.rows.query_rows(
            document_id, ORG, hostile, aggregation=Aggregation(SUM, hostile)
        ) == [{"sum": 2}]
        assert await backend.rows.query_rows(document_id, ORG, None, filters) == []

    async def test_tables_of_a_document_are_separate(
        self, backend: Backend, document_id: UUID
    ) -> None:
        for name, amount in ((None, 1), ("Sales", 2), ("Costs", 3)):
            await backend.rows.store_rows(document_id, ORG, name, [{"amount": amount}])

        await backend.rows.store_rows(document_id, ORG, "Sales", [])

        assert await backend.rows.query_rows(document_id, ORG, None) == [{"amount": 1}]
        assert await backend.rows.query_rows(document_id, ORG, "Sales") == []
        assert await backend.rows.query_rows(document_id, ORG, "Costs") == [{"amount": 3}]
        assert await backend.count_rows(document_id) == 2

    async def test_storing_twice_replaces_the_rows(
        self, backend: Backend, document_id: UUID
    ) -> None:
        neighbour_id = (await backend.create_document()).id
        for each_id in (neighbour_id, document_id, document_id):
            await backend.rows.store_rows(each_id, ORG, None, [{"n": 1}, {"n": 2}])
        assert await backend.count_rows(document_id) == 2

        await backend.rows.store_rows(document_id, ORG, None, [{"n": 3}])

        assert await backend.rows.query_rows(document_id, ORG, None) == [{"n": 3}]
        assert await backend.count_rows(document_id) == 1
        assert await backend.count_rows(neighbour_id) == 2

    async def test_concurrent_runs_leave_one_complete_set(
        self, backend: Backend, document_id: UUID
    ) -> None:
        runs = [[{"run": run, "n": n} for n in range(50 + run)] for run in range(5)]

        await asyncio.gather(
            *(backend.rows.store_rows(document_id, ORG, None, run) for run in runs)
        )

        stored = await backend.rows.query_rows(document_id, ORG, None)
        assert stored in runs
        assert await backend.count_rows(document_id) == len(stored)

    async def test_a_failed_run_keeps_the_earlier_rows(
        self, backend: Backend, document_id: UUID
    ) -> None:
        await backend.rows.store_rows(document_id, ORG, None, [{"n": 1}])

        def rows() -> Iterator[dict[str, Any]]:
            yield from ({"n": n} for n in range(MANY))
            raise RuntimeError("parser failed")

        with pytest.raises(RuntimeError, match="parser failed"):
            await backend.rows.store_rows(document_id, ORG, None, rows())

        assert await backend.rows.query_rows(document_id, ORG, None) == [{"n": 1}]
        assert await backend.count_rows(document_id) == 1

    async def test_reads_during_a_replacement_see_one_complete_set(
        self, backend: Backend, document_id: UUID
    ) -> None:
        sets = [[{"set": number, "n": n} for n in range(300)] for number in range(8)]
        await backend.rows.store_rows(document_id, ORG, None, sets[0])

        async def replace() -> None:
            for rows in sets[1:]:
                await backend.rows.store_rows(document_id, ORG, None, rows)

        replacing = asyncio.create_task(replace())
        reads = 0
        while not replacing.done():
            assert await backend.rows.query_rows(document_id, ORG, None) in sets
            assert len(await backend.rows.get_rows(document_id, ORG, None, range(300))) == 300
            reads += 1
        await replacing

        assert reads
        assert await backend.rows.query_rows(document_id, ORG, None) == sets[-1]

    async def test_rows_are_returned_by_position(
        self, backend: Backend, document_id: UUID
    ) -> None:
        rows = [{"n": n} for n in range(5)]
        await backend.rows.store_rows(document_id, ORG, None, rows)
        await backend.rows.store_rows(document_id, ORG, "Sheet", [{"n": "other table"}])

        async def get(table_name: str | None, indexes: list[int], org_id: str = ORG) -> Any:
            return await backend.rows.get_rows(document_id, org_id, table_name, indexes)

        assert await get(None, [3, 0, 99]) == {0: rows[0], 3: rows[3]}
        assert await get("Sheet", [0, 1]) == {0: {"n": "other table"}}
        assert await get("No such sheet", [0]) == {}
        assert await get(None, []) == {}
        assert await get(None, [0], OTHER_ORG) == {}

    async def test_other_org_can_neither_read_nor_replace(
        self, backend: Backend, document_id: UUID
    ) -> None:
        await backend.rows.store_rows(document_id, ORG, None, [{"salary": 100}])

        async def query(aggregation: Aggregation | None = None) -> Any:
            return await backend.rows.query_rows(
                document_id, OTHER_ORG, None, aggregation=aggregation
            )

        assert await query() == []
        assert await query(Aggregation(SUM, "salary")) == [{"sum": None}]
        assert await query(Aggregation(COUNT)) == [{"count": 0}]
        for replacement in ([{"salary": 0}], []):
            with pytest.raises(DocumentNotFoundError):
                await backend.rows.store_rows(document_id, OTHER_ORG, None, replacement)

        assert await backend.rows.query_rows(document_id, ORG, None) == [{"salary": 100}]

    async def test_missing_and_deleting_documents_get_no_rows(
        self, backend: Backend, document_id: UUID
    ) -> None:
        await backend.documents.update_status(document_id, DocumentStatus.DELETING)

        for each_id in (uuid4(), document_id):
            with pytest.raises(DocumentNotFoundError):
                await backend.rows.store_rows(each_id, ORG, None, [{"n": 1}])
            assert await backend.rows.query_rows(each_id, ORG, None) == []
            assert await backend.count_rows(each_id) == 0

    async def test_a_delete_ends_a_long_store_and_leaves_nothing(
        self, backend: Backend, document_id: UUID
    ) -> None:
        under_way = asyncio.Event()

        def endless_rows() -> Iterator[dict[str, Any]]:
            """Only stops being read once the store notices the delete."""
            for n in count():
                if n == MANY:
                    under_way.set()
                yield {"n": n}

        storing = asyncio.create_task(
            backend.rows.store_rows(document_id, ORG, None, endless_rows())
        )
        async with asyncio.timeout(60):
            await under_way.wait()
            await backend.documents.update_status(document_id, DocumentStatus.DELETING)
            await backend.documents.delete(document_id)
            with pytest.raises(DocumentNotFoundError):
                await storing

        assert await backend.documents.get_by_id(document_id) is None
        assert await backend.count_rows(document_id) == 0


class TestPostgresTabularStore(OnPostgres, TabularStoreContract):
    implementation = PostgresTabularStore


class TestMongoTabularStore(OnMongo, TabularStoreContract):
    implementation = MongoTabularStore
