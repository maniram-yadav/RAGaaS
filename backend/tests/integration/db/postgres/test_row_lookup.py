"""`RowLookupAnswerer` over real Postgres (testcontainers), from an uploaded CSV's own schema."""

from __future__ import annotations

import io
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.ingestion import CsvLoader, Document
from app.domain.processing import (
    AggregateFunction,
    Aggregation,
    AnswerMode,
    ColumnSelection,
    TabularColumnProfile,
)
from app.domain.processing.filter_extraction import FilterExtractor
from app.domain.processing.row_lookup import RowLookupAnswerer
from app.domain.users.entities import User
from app.infrastructure.db.postgres.document_repository import PostgresDocumentRepository
from app.infrastructure.db.postgres.tabular_store import PostgresTabularStore
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from tests.fakes import ConditionReadingLLM

SUM, AVG, COUNT = AggregateFunction
CSV = b"""day,region,revenue
2024-02-29,North,1000
2024-03-01,North,0.1
2024-03-31T23:59:59,South,0.2
2024-03-15,,50
2024-04-01,North,7000
"""
MARCH = ("in March 2024", "day", "eq", "2024-03")


@pytest.mark.parametrize("max_loaded_rows", [1000, 0])
@pytest.mark.parametrize(
    ("question", "columns", "aggregation", "conditions", "value", "row_count"),
    [
        ("Total revenue in March 2024", ["day", "revenue"], (SUM, "revenue"), [MARCH], 50.3, 3),
        (
            "Average revenue in North in March 2024",
            ["day", "region", "revenue"],
            (AVG, "revenue"),
            [MARCH, ("in North", "region", "eq", "North")],
            0.1,
            1,
        ),
        (
            "How many rows are not from North",
            ["region"],
            (COUNT, None),
            [("not from North", "region", "ne", "North")],
            2,
            2,
        ),
    ],
)
async def test_values_are_the_same_with_pandas_and_in_postgres(
    postgres_sessionmaker: async_sessionmaker[AsyncSession],
    question: str,
    columns: list[str],
    aggregation: tuple[AggregateFunction, str | None],
    conditions: list[tuple[Any, ...]],
    value: float,
    row_count: int,
    max_loaded_rows: int,
) -> None:
    user = await PostgresUserRepository(postgres_sessionmaker).create(
        User(email=f"{uuid4()}@example.com", hashed_password="hashed", name="Uploader")
    )
    document = await PostgresDocumentRepository(postgres_sessionmaker).create(
        Document(
            org_id="org-1",
            filename="sales.csv",
            file_type=".csv",
            storage_uri="file:///tmp/sales.csv",
            uploaded_by=user.id,
        )
    )
    raw = CsvLoader().load(io.BytesIO(CSV), filename="sales.csv")
    assert raw.tables is not None and raw.schema is not None
    store = PostgresTabularStore(postgres_sessionmaker)
    await store.store_rows(document.id, "org-1", None, raw.tables[0].rows())
    profiles = [
        TabularColumnProfile(
            document.id, None, column["name"], column["dtype"], "", column["sample_values"]
        )
        for column in raw.schema["tables"][0]["columns"]
    ]
    extractor = FilterExtractor(ConditionReadingLLM(*[{"conditions": conditions}] * 2))
    answerer = RowLookupAnswerer(store, extractor, max_loaded_rows)
    selection = ColumnSelection(
        None, tuple(columns), AnswerMode.ANALYTICAL, Aggregation(*aggregation), 0.9
    )

    answer = await answerer.answer(question, document.id, "org-1", selection, profiles)
    foreign = await answerer.answer(question, document.id, "org-2", selection, profiles)

    assert answer.is_answered, answer.unresolved
    assert (answer.value, answer.row_count) == (value, row_count)
    assert not foreign.is_answered
