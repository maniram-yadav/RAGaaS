"""The contract of `IDocumentRepository`."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest

from app.domain.ingestion import DocumentNotFoundError, DocumentStatus
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing import TabularColumnProfile
from app.infrastructure.db.mongo.document_repository import MongoDocumentRepository
from app.infrastructure.db.postgres.document_repository import PostgresDocumentRepository
from tests.contract.backends import ORG, OTHER_ORG, Backend, OnMongo, OnPostgres
from tests.contract.framework import Contract

SCHEMA: dict[str, Any] = {
    "tables": [
        {
            "name": None,
            "row_count": 2,
            "columns": [
                {"name": "net.price", "dtype": "float", "sample_values": [2.0, 0.1, None]},
                {"name": "$ref", "dtype": "integer", "sample_values": [10**20, True, -5]},
                {"name": "Région", "dtype": "string", "sample_values": ["Île", "$name", ""]},
            ],
            "sample_rows": [[2.0, 10**20, "Île"], [0.1, True, "$name"]],
        }
    ],
    # Names with a meaning in MongoDB, as keys.
    "$ref": {"$id": 1, "a.b": {"$set": []}},
}


class DocumentRepositoryContract(Contract):
    interface = IDocumentRepository

    @pytest.fixture
    def subject(self, backend: Backend) -> IDocumentRepository:
        return backend.documents

    async def test_create_round_trip(self, backend: Backend) -> None:
        uploader = await backend.create_user()

        created = await backend.create_document(
            filename="$filename.csv", file_type=".csv", uploaded_by=uploader, schema_json=SCHEMA
        )

        assert (created.org_id, created.filename, created.file_type, created.storage_uri) == (
            ORG,
            "$filename.csv",
            ".csv",
            "file:///tmp/sales.xlsx",
        )
        assert (created.uploaded_by, created.schema_json) == (uploader, SCHEMA)
        assert (created.status, created.error_reason) == (DocumentStatus.UPLOADED, None)
        assert created.created_at.tzinfo is not None
        assert await backend.documents.get_by_id(created.id) == created

    async def test_an_id_is_never_overwritten(self, backend: Backend) -> None:
        created = await backend.create_document()

        with pytest.raises(Exception, match="(?i)duplicate"):
            await backend.create_document(OTHER_ORG, id=created.id)

        assert await backend.documents.get_by_id(created.id) == created

    async def test_missing_document(self, backend: Backend) -> None:
        assert await backend.documents.get_by_id(uuid4()) is None
        with pytest.raises(DocumentNotFoundError):
            await backend.documents.update_status(uuid4(), DocumentStatus.READY)
        with pytest.raises(DocumentNotFoundError):
            await backend.documents.update_status(uuid4(), DocumentStatus.DELETING)
        with pytest.raises(DocumentNotFoundError):
            await backend.documents.delete(uuid4())

    async def test_list_by_org_is_limited_to_the_org_and_ordered(self, backend: Backend) -> None:
        org_id = f"org-{uuid4()}"
        created = []
        for number in range(3):
            created.append(await backend.create_document(org_id, filename=f"{number}.txt"))
            await asyncio.sleep(0.005)  # Backends may store times in milliseconds.
        await backend.create_document(OTHER_ORG)

        assert await backend.documents.list_by_org(org_id) == created
        assert await backend.documents.list_by_org("no-such-org") == []
        assert await backend.documents.count_by_org(org_id) == 3
        assert await backend.documents.count_by_org("no-such-org") == 0

    async def test_update_status_replaces_the_error_reason(self, backend: Backend) -> None:
        created = await backend.create_document()

        failed = await backend.documents.update_status(
            created.id, DocumentStatus.FAILED, error_reason="$reason"
        )
        assert failed == replace(created, status=DocumentStatus.FAILED, error_reason="$reason")
        assert await backend.documents.get_by_id(created.id) == failed

        retried = await backend.documents.update_status(created.id, DocumentStatus.PROCESSING)
        assert retried == replace(created, status=DocumentStatus.PROCESSING)

    async def test_update_schema_round_trips_and_changes_nothing_else(
        self, backend: Backend
    ) -> None:
        created = await backend.create_document(schema_json={"old": True})

        updated = await backend.documents.update_schema(created.id, ORG, SCHEMA)

        assert updated == replace(created, schema_json=SCHEMA)
        stored = await backend.documents.get_by_id(created.id)
        assert stored == updated
        # `==` doesn't tell `True` from `1`, or `2.0` from `2`.
        assert stored is not None
        assert repr(stored.schema_json) == repr(SCHEMA)

    async def test_update_schema_refuses_missing_other_org_and_deleting_documents(
        self, backend: Backend
    ) -> None:
        created = await backend.create_document()

        with pytest.raises(DocumentNotFoundError):
            await backend.documents.update_schema(uuid4(), ORG, SCHEMA)
        with pytest.raises(DocumentNotFoundError):
            await backend.documents.update_schema(created.id, OTHER_ORG, SCHEMA)
        await backend.documents.update_status(created.id, DocumentStatus.DELETING)
        with pytest.raises(DocumentNotFoundError):
            await backend.documents.update_schema(created.id, ORG, SCHEMA)

        stored = await backend.documents.get_by_id(created.id)
        assert stored == replace(created, status=DocumentStatus.DELETING)

    async def test_deleting_is_final(self, backend: Backend) -> None:
        created = await backend.create_document()
        await backend.documents.update_status(created.id, DocumentStatus.DELETING)

        for status in DocumentStatus:
            if status is not DocumentStatus.DELETING:
                with pytest.raises(DocumentNotFoundError):
                    await backend.documents.update_status(created.id, status)

        # A repeated delete request sets it again.
        again = await backend.documents.update_status(created.id, DocumentStatus.DELETING)
        assert again.status is DocumentStatus.DELETING

    async def test_no_concurrent_update_undoes_deleting(self, backend: Backend) -> None:
        for _ in range(10):
            created = await backend.create_document()

            await asyncio.gather(
                *(
                    backend.documents.update_status(created.id, status)
                    for status in (
                        DocumentStatus.PROCESSING,
                        DocumentStatus.READY,
                        DocumentStatus.DELETING,
                        DocumentStatus.FAILED,
                        DocumentStatus.READY,
                    )
                ),
                backend.documents.update_schema(created.id, ORG, SCHEMA),
                return_exceptions=True,
            )

            stored = await backend.documents.get_by_id(created.id)
            assert stored is not None
            assert stored.status is DocumentStatus.DELETING

    @pytest.mark.parametrize("marked", [False, True])
    async def test_delete_removes_the_document_with_its_profiles_and_rows(
        self, backend: Backend, marked: bool
    ) -> None:
        document, kept = await backend.create_document(), await backend.create_document()
        for each in (document, kept):
            profile = TabularColumnProfile(each.id, None, "n", "integer", "A number", [1])
            await backend.profiles.bulk_create(each.id, ORG, [profile])
            for table_name in (None, "Sales"):
                await backend.rows.store_rows(each.id, ORG, table_name, [{"n": 1}])
        if marked:  # As the API does it.
            await backend.documents.update_status(document.id, DocumentStatus.DELETING)

        await backend.documents.delete(document.id)

        assert await backend.documents.get_by_id(document.id) is None
        assert await backend.count_profiles(document.id) == 0
        assert await backend.count_rows(document.id) == 0
        assert await backend.profiles.get_by_document(document.id, ORG) == []
        assert await backend.rows.query_rows(document.id, ORG, None) == []
        assert await backend.documents.get_by_id(kept.id) == kept
        assert await backend.count_profiles(kept.id) == 1
        assert await backend.count_rows(kept.id) == 2


class TestPostgresDocumentRepository(OnPostgres, DocumentRepositoryContract):
    implementation = PostgresDocumentRepository


class TestMongoDocumentRepository(OnMongo, DocumentRepositoryContract):
    implementation = MongoDocumentRepository
