"""The contract of `ITabularProfileRepository`."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.domain.ingestion import DocumentNotFoundError, DocumentStatus
from app.domain.processing import ITabularProfileRepository, TabularColumnProfile
from app.infrastructure.db.mongo.tabular_profile_repository import MongoTabularProfileRepository
from app.infrastructure.db.postgres.tabular_profile_repository import (
    PostgresTabularProfileRepository,
)
from tests.contract.backends import ORG, OTHER_ORG, Backend, OnMongo, OnPostgres
from tests.contract.framework import Contract


def _profile(document_id: UUID, column_name: str, **overrides: Any) -> TabularColumnProfile:
    values: dict[str, Any] = {
        "table_name": None,
        "dtype": "integer",
        "description": f"What {column_name} means",
        "sample_values": [1, 2],
        **overrides,
    }
    return TabularColumnProfile(document_id=document_id, column_name=column_name, **values)


class TabularProfileRepositoryContract(Contract):
    interface = ITabularProfileRepository

    @pytest.fixture
    def subject(self, backend: Backend) -> ITabularProfileRepository:
        return backend.profiles

    @pytest.fixture
    async def document_id(self, backend: Backend) -> UUID:
        return (await backend.create_document()).id

    async def test_profiles_round_trip_in_the_given_order(
        self, backend: Backend, document_id: UUID
    ) -> None:
        profiles = [
            _profile(document_id, "region", table_name="Sales", sample_values=["Île", "$x", ""]),
            _profile(document_id, "$ref.amount", table_name="Sales", sample_values=[2.0, 10**20]),
            _profile(document_id, "region", table_name="Costs", sample_values=[True, 1, None]),
            _profile(document_id, "region", sample_values=[]),
        ]

        await backend.profiles.bulk_create(document_id, ORG, profiles)
        stored = await backend.profiles.get_by_document(document_id, ORG)

        assert stored == profiles
        # `==` doesn't tell `True` from `1`, or `2.0` from `2`.
        assert repr(stored) == repr(profiles)

    async def test_many_long_names_keep_their_order(
        self, backend: Backend, document_id: UUID
    ) -> None:
        # As many columns as an Excel sheet can have.
        names = [f"column_{number}" for number in range(16_384)]
        names[5:7] = ["x" * 20_000 + "1", "x" * 20_000 + "2"]

        await backend.profiles.bulk_create(
            document_id, ORG, [_profile(document_id, name) for name in names]
        )

        stored = await backend.profiles.get_by_document(document_id, ORG)
        assert [profile.column_name for profile in stored] == names

    async def test_repeating_replaces_the_profiles_of_this_document_only(
        self, backend: Backend, document_id: UUID
    ) -> None:
        neighbour_id = (await backend.create_document()).id
        neighbours = [_profile(neighbour_id, "region")]
        await backend.profiles.bulk_create(neighbour_id, ORG, neighbours)
        profiles = [_profile(document_id, "region"), _profile(document_id, "old")]
        await backend.profiles.bulk_create(document_id, ORG, profiles)

        # A retry may pass the same entities again, or build new ones.
        await backend.profiles.bulk_create(document_id, ORG, profiles)
        assert await backend.profiles.get_by_document(document_id, ORG) == profiles
        rebuilt = [replace(profiles[0], id=uuid4(), description="New")]
        await backend.profiles.bulk_create(document_id, ORG, rebuilt)

        assert await backend.profiles.get_by_document(document_id, ORG) == rebuilt
        assert await backend.count_profiles(document_id) == 1
        await backend.profiles.bulk_create(document_id, ORG, [])
        assert await backend.profiles.get_by_document(document_id, ORG) == []
        assert await backend.count_profiles(document_id) == 0
        assert await backend.profiles.get_by_document(neighbour_id, ORG) == neighbours

    async def test_concurrent_runs_leave_one_complete_set(
        self, backend: Backend, document_id: UUID
    ) -> None:
        runs = [
            [_profile(document_id, name) for name in ("region", "amount", f"only in run {run}")]
            for run in range(5)
        ]

        await asyncio.gather(
            *(backend.profiles.bulk_create(document_id, ORG, run) for run in runs)
        )

        assert await backend.profiles.get_by_document(document_id, ORG) in runs
        assert await backend.count_profiles(document_id) == 3

    @pytest.mark.parametrize("table_name", [None, "Sales"])
    async def test_duplicate_columns_are_refused_and_earlier_profiles_kept(
        self, backend: Backend, document_id: UUID, table_name: str | None
    ) -> None:
        earlier = [_profile(document_id, "region", table_name=table_name)]
        await backend.profiles.bulk_create(document_id, ORG, earlier)
        twice = [_profile(document_id, "amount", table_name=table_name) for _ in range(2)]

        with pytest.raises(backend.duplicate_column_error):
            await backend.profiles.bulk_create(document_id, ORG, twice)

        assert await backend.profiles.get_by_document(document_id, ORG) == earlier
        assert await backend.count_profiles(document_id) == 1

    async def test_profiles_of_another_document_are_refused(
        self, backend: Backend, document_id: UUID
    ) -> None:
        foreign_id = (await backend.create_document(OTHER_ORG)).id

        with pytest.raises(ValueError, match=str(document_id)):
            await backend.profiles.bulk_create(document_id, ORG, [_profile(foreign_id, "region")])

        assert await backend.count_profiles(foreign_id) == 0

    async def test_other_org_can_neither_read_nor_replace(
        self, backend: Backend, document_id: UUID
    ) -> None:
        profiles = [_profile(document_id, "salary")]
        await backend.profiles.bulk_create(document_id, ORG, profiles)

        assert await backend.profiles.get_by_document(document_id, OTHER_ORG) == []
        for replacement in ([_profile(document_id, "hacked")], []):
            with pytest.raises(DocumentNotFoundError):
                await backend.profiles.bulk_create(document_id, OTHER_ORG, replacement)

        assert await backend.profiles.get_by_document(document_id, ORG) == profiles

    async def test_missing_and_deleting_documents_get_no_profiles(
        self, backend: Backend, document_id: UUID
    ) -> None:
        await backend.documents.update_status(document_id, DocumentStatus.DELETING)

        for each_id in (uuid4(), document_id):
            with pytest.raises(DocumentNotFoundError):
                await backend.profiles.bulk_create(each_id, ORG, [_profile(each_id, "region")])
            assert await backend.profiles.get_by_document(each_id, ORG) == []
            assert await backend.count_profiles(each_id) == 0


class TestPostgresTabularProfileRepository(OnPostgres, TabularProfileRepositoryContract):
    implementation = PostgresTabularProfileRepository


class TestMongoTabularProfileRepository(OnMongo, TabularProfileRepositoryContract):
    implementation = MongoTabularProfileRepository
