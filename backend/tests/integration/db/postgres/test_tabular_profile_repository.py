"""Integration tests for `PostgresTabularProfileRepository` against a real
Postgres (testcontainers), migrated with Alembic.
"""

from __future__ import annotations

import asyncio
import io
import random
import string
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.ingestion import (
    CsvLoader,
    Document,
    DocumentNotFoundError,
    DocumentStatus,
    ExcelLoader,
)
from app.domain.processing import TabularColumnProfile
from app.domain.users.entities import User
from app.infrastructure.db.postgres.document_repository import PostgresDocumentRepository
from app.infrastructure.db.postgres.models import TabularColumnProfileModel
from app.infrastructure.db.postgres.tabular_profile_repository import (
    PostgresTabularProfileRepository,
)
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository

Sessionmaker = async_sessionmaker[AsyncSession]

ORG = "org-1"
OTHER_ORG = "org-2"


@pytest.fixture
def repo(postgres_sessionmaker: Sessionmaker) -> PostgresTabularProfileRepository:
    return PostgresTabularProfileRepository(postgres_sessionmaker)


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


def _profile(document_id: UUID, column_name: str, **overrides: Any) -> TabularColumnProfile:
    values: dict[str, Any] = {
        "table_name": None,
        "dtype": "integer",
        "description": f"What {column_name} means",
        "sample_values": [1, 2],
        **overrides,
    }
    return TabularColumnProfile(document_id=document_id, column_name=column_name, **values)


def _profiles_of(document_id: UUID, schema: dict[str, Any] | None) -> list[TabularColumnProfile]:
    """One profile per column of a schema as the loaders extract it."""
    assert schema is not None
    return [
        TabularColumnProfile(
            document_id=document_id,
            table_name=table["name"],
            column_name=column["name"],
            dtype=column["dtype"],
            description=f"{column['name']} in {table['name']}",
            sample_values=column["sample_values"],
        )
        for table in schema["tables"]
        for column in table["columns"]
    ]


async def _count_rows(sessionmaker: Sessionmaker, document_id: UUID) -> int:
    async with sessionmaker() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(TabularColumnProfileModel)
            .where(TabularColumnProfileModel.document_id == document_id)
        )
    return count or 0


async def test_csv_profiles_round_trip(
    repo: PostgresTabularProfileRepository, document_id: UUID
) -> None:
    csv = (
        "Région,amount,rate,paid,day,note\n"
        "Île-de-France,9007199254740993,0.1,true,2024-01-31,\n"
        "02134,-5,2.5,false,2024-02-29,\n"
    )
    schema = CsvLoader().load(io.BytesIO(csv.encode()), filename="sales.csv").schema
    profiles = _profiles_of(document_id, schema)
    assert [profile.dtype for profile in profiles] == [
        "string",
        "integer",
        "float",
        "boolean",
        "datetime",
        "empty",
    ]

    await repo.bulk_create(document_id, ORG, profiles)
    stored = await repo.get_by_document(document_id, ORG)

    # Every field, ids included, and in the order of the file.
    assert stored == profiles
    assert all(profile.table_name is None for profile in stored)
    # `==` doesn't tell `True` from `1`.
    assert [type(value) for value in stored[3].sample_values] == [bool, bool]


async def test_same_column_names_on_two_sheets_are_separate_profiles(
    repo: PostgresTabularProfileRepository, document_id: UUID
) -> None:
    workbook = Workbook()
    # Not in alphabetical order, to tell the file's order from a sorted one.
    for title, rows in {
        "Sales": [["region", "amount"], ["North", 10]],
        "Costs": [["region", "amount"], ["South", 2.5]],
    }.items():
        sheet = workbook.create_sheet(title)
        for row in rows:
            sheet.append(row)
    file = io.BytesIO()
    workbook.save(file)
    file.seek(0)
    schema = ExcelLoader().load(file, filename="sales.xlsx").schema
    profiles = _profiles_of(document_id, schema)

    await repo.bulk_create(document_id, ORG, profiles)
    stored = await repo.get_by_document(document_id, ORG)

    assert stored == profiles
    assert [(p.table_name, p.column_name, p.sample_values) for p in stored] == [
        ("Sales", "region", ["North"]),
        ("Sales", "amount", [10]),
        ("Costs", "region", ["South"]),
        ("Costs", "amount", [2.5]),
    ]


async def test_many_columns_keep_their_order(
    repo: PostgresTabularProfileRepository, document_id: UUID
) -> None:
    # As many columns as an Excel sheet can have.
    names = [f"column_{number}" for number in range(16_384)]

    await repo.bulk_create(document_id, ORG, [_profile(document_id, name) for name in names])

    stored = await repo.get_by_document(document_id, ORG)
    assert [profile.column_name for profile in stored] == names


async def test_very_long_column_names_are_stored_whole(
    repo: PostgresTabularProfileRepository, document_id: UUID
) -> None:
    # Random, so that Postgres can't compress it below the index entry limit.
    prefix = "".join(random.Random(27).choices(string.ascii_letters, k=20_000))
    names = [f"{prefix}1", f"{prefix}2"]

    await repo.bulk_create(document_id, ORG, [_profile(document_id, name) for name in names])

    stored = await repo.get_by_document(document_id, ORG)
    assert [profile.column_name for profile in stored] == names


async def test_repeating_bulk_create_leaves_no_duplicates(
    repo: PostgresTabularProfileRepository,
    document_id: UUID,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    profiles = [_profile(document_id, "region"), _profile(document_id, "amount")]
    await repo.bulk_create(document_id, ORG, profiles)

    # A retry may pass the same entities again, or build new ones.
    await repo.bulk_create(document_id, ORG, profiles)
    rebuilt = [replace(profile, id=uuid4()) for profile in profiles]
    await repo.bulk_create(document_id, ORG, rebuilt)

    assert await repo.get_by_document(document_id, ORG) == rebuilt
    assert await _count_rows(postgres_sessionmaker, document_id) == 2


async def test_bulk_create_removes_outdated_profiles_of_this_document_only(
    repo: PostgresTabularProfileRepository,
    document_id: UUID,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    neighbour_id = await _create_document(postgres_sessionmaker)
    neighbours = [_profile(neighbour_id, "region")]
    await repo.bulk_create(neighbour_id, ORG, neighbours)
    await repo.bulk_create(
        document_id, ORG, [_profile(document_id, "region"), _profile(document_id, "old")]
    )
    current = [_profile(document_id, "region", description="New", dtype="string")]

    await repo.bulk_create(document_id, ORG, current)

    assert await repo.get_by_document(document_id, ORG) == current
    assert await repo.get_by_document(neighbour_id, ORG) == neighbours

    await repo.bulk_create(document_id, ORG, [])
    assert await repo.get_by_document(document_id, ORG) == []


async def test_concurrent_bulk_creates_leave_one_complete_set(
    repo: PostgresTabularProfileRepository, document_id: UUID
) -> None:
    runs = [
        [
            _profile(document_id, name, description=f"run {run}")
            for name in ("region", "amount", f"only in run {run}")
        ]
        for run in range(5)
    ]

    await asyncio.gather(*(repo.bulk_create(document_id, ORG, run) for run in runs))

    assert await repo.get_by_document(document_id, ORG) in runs


@pytest.mark.parametrize("table_name", [None, "Sales"])
async def test_duplicate_columns_are_refused_and_earlier_profiles_kept(
    repo: PostgresTabularProfileRepository, document_id: UUID, table_name: str | None
) -> None:
    earlier = [_profile(document_id, "region", table_name=table_name)]
    await repo.bulk_create(document_id, ORG, earlier)

    with pytest.raises(IntegrityError, match="uq_tabular_column_profiles"):
        await repo.bulk_create(
            document_id,
            ORG,
            [_profile(document_id, "amount", table_name=table_name) for _ in range(2)],
        )

    assert await repo.get_by_document(document_id, ORG) == earlier


async def test_other_org_can_neither_read_nor_replace(
    repo: PostgresTabularProfileRepository, document_id: UUID
) -> None:
    profiles = [_profile(document_id, "salary")]
    await repo.bulk_create(document_id, ORG, profiles)

    assert await repo.get_by_document(document_id, OTHER_ORG) == []
    for replacement in ([_profile(document_id, "hacked")], []):
        with pytest.raises(DocumentNotFoundError):
            await repo.bulk_create(document_id, OTHER_ORG, replacement)

    assert await repo.get_by_document(document_id, ORG) == profiles


async def test_profiles_of_another_document_are_refused(
    repo: PostgresTabularProfileRepository,
    document_id: UUID,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    foreign_id = await _create_document(postgres_sessionmaker, OTHER_ORG)

    with pytest.raises(ValueError, match=str(document_id)):
        await repo.bulk_create(document_id, ORG, [_profile(foreign_id, "region")])

    assert await _count_rows(postgres_sessionmaker, foreign_id) == 0


async def test_missing_document(repo: PostgresTabularProfileRepository) -> None:
    missing_id = uuid4()

    assert await repo.get_by_document(missing_id, ORG) == []
    with pytest.raises(DocumentNotFoundError):
        await repo.bulk_create(missing_id, ORG, [_profile(missing_id, "region")])


async def test_document_being_deleted_gets_no_profiles(
    repo: PostgresTabularProfileRepository,
    documents: PostgresDocumentRepository,
    document_id: UUID,
) -> None:
    await documents.update_status(document_id, DocumentStatus.DELETING)

    with pytest.raises(DocumentNotFoundError):
        await repo.bulk_create(document_id, ORG, [_profile(document_id, "region")])


async def test_deleting_a_document_deletes_its_profiles(
    repo: PostgresTabularProfileRepository,
    documents: PostgresDocumentRepository,
    document_id: UUID,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    kept_id = await _create_document(postgres_sessionmaker)
    for each_id in (document_id, kept_id):
        await repo.bulk_create(each_id, ORG, [_profile(each_id, "region")])

    await documents.delete(document_id)

    assert await documents.get_by_id(document_id) is None
    assert await _count_rows(postgres_sessionmaker, document_id) == 0
    assert await _count_rows(postgres_sessionmaker, kept_id) == 1
