"""Integration tests for `PostgresTabularStore` against a real Postgres
(testcontainers), migrated with Alembic.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.ingestion import (
    CsvLoader,
    Document,
    DocumentNotFoundError,
    DocumentStatus,
    ExcelLoader,
    TabularTable,
)
from app.domain.processing import AggregateFunction, Aggregation, FilterOperator, RowFilter
from app.domain.users.entities import User
from app.infrastructure.db.postgres.document_repository import PostgresDocumentRepository
from app.infrastructure.db.postgres.models import TabularRowModel
from app.infrastructure.db.postgres.tabular_store import INSERT_BATCH_SIZE, PostgresTabularStore
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository

Sessionmaker = async_sessionmaker[AsyncSession]

FIXTURES_DIR = (
    Path(__file__).parents[3] / "unit" / "domain" / "ingestion" / "loaders" / "fixtures"
)
ORG = "org-1"
OTHER_ORG = "org-2"
EQ, NE, LT, LTE, GT, GTE = FilterOperator
SUM, AVG, COUNT = AggregateFunction


@pytest.fixture
def store(postgres_sessionmaker: Sessionmaker) -> PostgresTabularStore:
    return PostgresTabularStore(postgres_sessionmaker)


@pytest.fixture
def documents(postgres_sessionmaker: Sessionmaker) -> PostgresDocumentRepository:
    return PostgresDocumentRepository(postgres_sessionmaker)


async def _create_document(sessionmaker: Sessionmaker, org_id: str = ORG) -> UUID:
    user = await PostgresUserRepository(sessionmaker).create(
        User(email=f"uploader-{uuid4()}@example.com", hashed_password="hashed", name="Uploader")
    )
    document = await PostgresDocumentRepository(sessionmaker).create(
        Document(
            org_id=org_id,
            filename="sales.xlsx",
            file_type=".xlsx",
            storage_uri="file:///tmp/sales.xlsx",
            uploaded_by=user.id,
        )
    )
    return document.id


@pytest.fixture
async def document_id(postgres_sessionmaker: Sessionmaker) -> UUID:
    return await _create_document(postgres_sessionmaker)


def _csv_table(content: bytes) -> TabularTable:
    tables = CsvLoader().load(io.BytesIO(content), filename="sales.csv").tables
    assert tables is not None
    (table,) = tables
    return table


async def _count_rows(sessionmaker: Sessionmaker, document_id: UUID) -> int:
    async with sessionmaker() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(TabularRowModel)
            .where(TabularRowModel.document_id == document_id)
        )
    return count or 0


async def test_filtered_aggregation_over_the_sample_csv(
    store: PostgresTabularStore, document_id: UUID
) -> None:
    """The story's first acceptance criterion."""
    table = _csv_table((FIXTURES_DIR / "sample.csv").read_bytes())
    await store.store_rows(document_id, ORG, table.name, table.rows())

    async def query(function: AggregateFunction, column: str | None, *filters: RowFilter) -> Any:
        return await store.query_rows(
            document_id, ORG, None, filters, Aggregation(function, column)
        )

    desks = RowFilter("product", EQ, "Desk")
    in_stock = RowFilter("in_stock", EQ, True)
    # Prices in stock: 199.5, 15 and one missing.
    assert await query(SUM, "price", in_stock) == [{"sum": 214.5}]
    assert await query(AVG, "price", in_stock) == [{"avg": 107.25}]
    assert await query(COUNT, "price", in_stock) == [{"count": 2}]
    assert await query(COUNT, None, in_stock) == [{"count": 3}]
    assert await query(SUM, "units", desks, in_stock) == [{"sum": 20}]
    assert await query(AVG, "units", RowFilter("price", LT, 100)) == [{"avg": 25.0}]
    assert await query(SUM, "units", RowFilter("product", EQ, "Sofa")) == [{"sum": None}]
    assert await query(COUNT, None, RowFilter("product", EQ, "Sofa")) == [{"count": 0}]


async def test_every_row_is_stored_whole_and_in_order(
    store: PostgresTabularStore, document_id: UUID
) -> None:
    """More rows than one batch, each with text longer than the schema's samples."""
    row_count = 2 * INSERT_BATCH_SIZE + 1
    table = _csv_table(
        b"id,note\n" + b"".join(b"%d,%s\n" % (n, b"long " * 60) for n in range(row_count))
    )

    await store.store_rows(document_id, ORG, table.name, table.rows())

    rows = await store.query_rows(document_id, ORG, None)
    assert rows == [{"id": n, "note": "long " * 60} for n in range(row_count)]
    assert await store.query_rows(
        document_id, ORG, None, aggregation=Aggregation(SUM, "id")
    ) == [{"sum": row_count * (row_count - 1) // 2}]


async def test_values_survive_storage(store: PostgresTabularStore, document_id: UUID) -> None:
    table = _csv_table(
        "Région,amount,rate,paid,day,overflow,empty\n"
        "Île-de-France,9007199254740993,0.1,true,2024-01-31,1e999,\n"
        "02134,-5,2.0,false,N/A,1.5,\n".encode()
    )

    await store.store_rows(document_id, ORG, None, table.rows())
    first, second = await store.query_rows(document_id, ORG, None)

    assert first == {
        "Région": "Île-de-France",
        "amount": 9007199254740993,
        "rate": 0.1,
        "paid": True,
        "day": "2024-01-31T00:00:00",
        "overflow": None,
        "empty": None,
    }
    assert second == {
        "Région": "02134",
        "amount": -5,
        "rate": 2.0,
        "paid": False,
        "day": None,
        "overflow": 1.5,
        "empty": None,
    }
    # `==` doesn't tell `True` from `1`, or `2` from `2.0`.
    assert [type(second[name]) for name in ("amount", "rate", "paid")] == [int, float, bool]


async def test_sheets_with_the_same_columns_are_queried_separately(
    store: PostgresTabularStore, document_id: UUID
) -> None:
    workbook = Workbook()
    for title, amounts in {"Sales": [10, 20], "Costs": [1, 2.5]}.items():
        sheet = workbook.create_sheet(title)
        sheet.append(["region", "amount"])
        for amount in amounts:
            sheet.append(["North", amount])
    file = io.BytesIO()
    workbook.save(file)
    file.seek(0)
    tables = ExcelLoader().load(file, filename="book.xlsx").tables
    assert tables is not None

    for table in tables:
        await store.store_rows(document_id, ORG, table.name, table.rows())

    total = Aggregation(SUM, "amount")
    north = [RowFilter("region", EQ, "North")]
    assert await store.query_rows(document_id, ORG, "Sales", north, total) == [{"sum": 30}]
    assert await store.query_rows(document_id, ORG, "Costs", north, total) == [{"sum": 3.5}]
    assert await store.query_rows(document_id, ORG, "Costs") == [
        {"region": "North", "amount": 1},
        {"region": "North", "amount": 2.5},
    ]
    # `None` is the table of a CSV, not "any sheet".
    assert await store.query_rows(document_id, ORG, None) == []

    # Replacing one sheet leaves the other alone.
    await store.store_rows(document_id, ORG, "Sales", [])
    assert await store.query_rows(document_id, ORG, "Sales") == []
    assert len(await store.query_rows(document_id, ORG, "Costs")) == 2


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
]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ([RowFilter("cell", EQ, 5)], [0]),
        ([RowFilter("cell", EQ, 10)], [1]),
        ([RowFilter("cell", EQ, "5")], [2]),
        ([RowFilter("cell", EQ, True)], [5]),
        ([RowFilter("cell", EQ, None)], [6]),
        ([RowFilter("cell", NE, None)], [0, 1, 2, 3, 4, 5, 7, 8]),
        ([RowFilter("cell", NE, 5)], [1, 2, 3, 4, 5, 6, 7, 8]),
        # 10 > 9 as numbers, though not as text.
        ([RowFilter("cell", GT, 9)], [1]),
        ([RowFilter("cell", GTE, 5)], [0, 1]),
        ([RowFilter("cell", LTE, 5.0)], [0]),
        ([RowFilter("cell", LT, 5)], []),
        ([RowFilter("cell", GTE, "Zoo")], [3, 4]),
        ([RowFilter("cell", GTE, "2024-03-01"), RowFilter("cell", LT, "2024-04-01")], [7]),
        ([RowFilter("unknown", EQ, None)], list(range(9))),
        ([RowFilter("unknown", NE, None)], []),
        ([RowFilter("unknown", LT, 5)], []),
    ],
)
async def test_filters_compare_values_of_the_same_kind(
    store: PostgresTabularStore, document_id: UUID, filters: list[RowFilter], expected: list[int]
) -> None:
    await store.store_rows(document_id, ORG, None, MIXED)

    rows = await store.query_rows(document_id, ORG, None, filters)

    assert [row["id"] for row in rows] == expected


async def test_aggregations_skip_cells_that_are_not_numbers(
    store: PostgresTabularStore, document_id: UUID
) -> None:
    await store.store_rows(document_id, ORG, None, MIXED)

    async def query(function: AggregateFunction, column: str) -> Any:
        (row,) = await store.query_rows(
            document_id, ORG, None, aggregation=Aggregation(function, column)
        )
        return row[function.value]

    assert await query(SUM, "cell") == 15
    assert await query(AVG, "cell") == 7.5
    assert await query(COUNT, "cell") == 8
    assert await query(SUM, "unknown") is None
    assert await query(COUNT, "unknown") == 0


@pytest.mark.parametrize(
    ("cells", "total"), [([1000, 2000], 3000), ([0.1, 0.2], 0.3), ([-5, 5], 0), ([10**30], 10**30)]
)
async def test_sums_are_exact_and_keep_whole_numbers(
    store: PostgresTabularStore, document_id: UUID, cells: list[Any], total: Any
) -> None:
    await store.store_rows(document_id, ORG, None, [{"n": cell} for cell in cells])

    (row,) = await store.query_rows(document_id, ORG, None, aggregation=Aggregation(SUM, "n"))

    assert (row["sum"], type(row["sum"])) == (total, type(total))


@pytest.mark.parametrize("hostile", ["x' OR '1'='1", "\"; DROP TABLE tabular_rows; --", ":n %s $1"])
async def test_names_and_values_from_users_are_never_sql(
    store: PostgresTabularStore, document_id: UUID, hostile: str
) -> None:
    await store.store_rows(document_id, ORG, hostile, [{hostile: hostile}, {hostile: 2}])
    filters = [RowFilter(hostile, EQ, hostile), RowFilter(hostile, GTE, hostile)]

    assert await store.query_rows(document_id, ORG, hostile, filters) == [{hostile: hostile}]
    assert await store.query_rows(
        document_id, ORG, hostile, aggregation=Aggregation(SUM, hostile)
    ) == [{"sum": 2}]
    assert await store.query_rows(document_id, ORG, None, filters) == []


async def test_storing_twice_replaces_the_rows(
    store: PostgresTabularStore, document_id: UUID, postgres_sessionmaker: Sessionmaker
) -> None:
    neighbour_id = await _create_document(postgres_sessionmaker)
    for each_id in (neighbour_id, document_id, document_id):
        await store.store_rows(each_id, ORG, None, [{"n": 1}, {"n": 2}])
    assert await _count_rows(postgres_sessionmaker, document_id) == 2

    await store.store_rows(document_id, ORG, None, [{"n": 3}])

    assert await store.query_rows(document_id, ORG, None) == [{"n": 3}]
    assert await _count_rows(postgres_sessionmaker, neighbour_id) == 2


async def test_concurrent_runs_leave_one_complete_set(
    store: PostgresTabularStore, document_id: UUID
) -> None:
    runs = [[{"run": run, "n": n} for n in range(50 + run)] for run in range(5)]

    await asyncio.gather(*(store.store_rows(document_id, ORG, None, run) for run in runs))

    assert await store.query_rows(document_id, ORG, None) in runs


async def test_a_failed_run_keeps_the_earlier_rows(
    store: PostgresTabularStore, document_id: UUID
) -> None:
    await store.store_rows(document_id, ORG, None, [{"n": 1}])

    def rows() -> Iterator[dict[str, Any]]:
        yield from ({"n": n} for n in range(INSERT_BATCH_SIZE))
        raise RuntimeError("parser failed")

    with pytest.raises(RuntimeError, match="parser failed"):
        await store.store_rows(document_id, ORG, None, rows())

    assert await store.query_rows(document_id, ORG, None) == [{"n": 1}]


async def test_other_org_can_neither_read_nor_replace(
    store: PostgresTabularStore, document_id: UUID
) -> None:
    await store.store_rows(document_id, ORG, None, [{"salary": 100}])

    assert await store.query_rows(document_id, OTHER_ORG, None) == []
    assert await store.query_rows(
        document_id, OTHER_ORG, None, [RowFilter("salary", NE, 0)]
    ) == []
    assert await store.query_rows(
        document_id, OTHER_ORG, None, aggregation=Aggregation(SUM, "salary")
    ) == [{"sum": None}]
    for replacement in ([{"salary": 0}], []):
        with pytest.raises(DocumentNotFoundError):
            await store.store_rows(document_id, OTHER_ORG, None, replacement)

    assert await store.query_rows(document_id, ORG, None) == [{"salary": 100}]


async def test_missing_document(store: PostgresTabularStore) -> None:
    assert await store.query_rows(uuid4(), ORG, None) == []
    with pytest.raises(DocumentNotFoundError):
        await store.store_rows(uuid4(), ORG, None, [{"n": 1}])


async def test_a_document_being_deleted_gets_no_rows(
    store: PostgresTabularStore, documents: PostgresDocumentRepository, document_id: UUID
) -> None:
    await documents.update_status(document_id, DocumentStatus.DELETING)

    with pytest.raises(DocumentNotFoundError):
        await store.store_rows(document_id, ORG, None, [{"n": 1}])


async def test_a_delete_during_a_long_store_is_not_blocked_and_ends_it(
    store: PostgresTabularStore,
    documents: PostgresDocumentRepository,
    document_id: UUID,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    first_batch_stored, marked = asyncio.Event(), asyncio.Event()
    execute = AsyncSession.execute
    batches = 0

    async def _execute(self: AsyncSession, statement: Any, params: Any = None, **kw: Any) -> Any:
        """Pause the store after its first INSERT, with its transaction still open."""
        nonlocal batches
        result = await execute(self, statement, params, **kw)
        if isinstance(params, list) and len(params) == INSERT_BATCH_SIZE:
            batches += 1
            first_batch_stored.set()
            await marked.wait()
        return result

    rows = [{"n": n} for n in range(3 * INSERT_BATCH_SIZE)]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AsyncSession, "execute", _execute)
        storing = asyncio.create_task(store.store_rows(document_id, ORG, None, rows))
        async with asyncio.timeout(10):
            await first_batch_stored.wait()
            # Would time out if the store locked the document against updates.
            await documents.update_status(document_id, DocumentStatus.DELETING)
            marked.set()
            with pytest.raises(DocumentNotFoundError):
                await storing

    assert batches == 1
    assert await _count_rows(postgres_sessionmaker, document_id) == 0
    await documents.delete(document_id)


async def test_deleting_a_document_deletes_its_rows(
    store: PostgresTabularStore,
    documents: PostgresDocumentRepository,
    document_id: UUID,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    kept_id = await _create_document(postgres_sessionmaker)
    for each_id in (document_id, kept_id):
        for table_name in (None, "Sales"):
            await store.store_rows(each_id, ORG, table_name, [{"n": 1}])

    await documents.delete(document_id)

    assert await _count_rows(postgres_sessionmaker, document_id) == 0
    assert await _count_rows(postgres_sessionmaker, kept_id) == 2


async def test_rows_are_returned_by_position(
    postgres_sessionmaker: Sessionmaker, store: PostgresTabularStore, document_id: UUID
) -> None:
    rows = [{"n": n} for n in range(5)]
    await store.store_rows(document_id, ORG, None, rows)
    await store.store_rows(document_id, ORG, "Sheet", [{"n": "other table"}])

    assert await store.query_rows(document_id, ORG, None) == rows
    assert await store.get_rows(document_id, ORG, None, [3, 0, 99]) == {0: rows[0], 3: rows[3]}
    assert await store.get_rows(document_id, ORG, "Sheet", [0, 1]) == {0: {"n": "other table"}}
    assert await store.get_rows(document_id, ORG, None, []) == {}
    assert await store.get_rows(document_id, OTHER_ORG, None, [0]) == {}
