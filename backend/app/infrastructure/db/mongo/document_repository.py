"""`MongoDocumentRepository` — `IDocumentRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pymongo import ASCENDING, ReturnDocument

from app.core.repository_factory import register_document_repository
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.ingestion.repository import IDocumentRepository
from app.infrastructure.db.mongo.connection import (
    COLUMN_PROFILES,
    DOCUMENTS,
    TABULAR_ROWS,
    MongoConnection,
    get_mongo_connection,
    insert_with_server_time,
)
from app.infrastructure.db.mongo.json_text import from_json_text, to_json_text

#: What is deleted with a document, by its `document_id`.
DEPENDENT_COLLECTIONS = (COLUMN_PROFILES, TABULAR_ROWS)

_NOT_DELETING = {"status": {"$ne": DocumentStatus.DELETING.value}}


def _to_entity(record: Mapping[str, Any]) -> Document:
    return Document(
        id=record["_id"],
        org_id=record["org_id"],
        filename=record["filename"],
        file_type=record["file_type"],
        storage_uri=record["storage_uri"],
        schema_json=from_json_text(record["schema_json"]),
        status=DocumentStatus(record["status"]),
        error_reason=record["error_reason"],
        uploaded_by=record["uploaded_by"],
        created_at=record["created_at"],
    )


class MongoDocumentRepository(IDocumentRepository):
    """Motor implementation of `IDocumentRepository`.

    A stored document also has the field `record_sets`, see `RecordSets`.
    """

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection

    async def create(self, document: Document) -> Document:
        documents = await self._connection.collection(DOCUMENTS)
        fields = {
            "org_id": document.org_id,
            "filename": document.filename,
            "file_type": document.file_type,
            "storage_uri": document.storage_uri,
            "schema_json": to_json_text(document.schema_json),
            "status": DocumentStatus(document.status).value,
            "error_reason": document.error_reason,
            "uploaded_by": document.uploaded_by,
        }
        return _to_entity(
            await insert_with_server_time(documents, document.id, fields, ("created_at",))
        )

    async def get_by_id(self, document_id: UUID) -> Document | None:
        documents = await self._connection.collection(DOCUMENTS)
        record = await documents.find_one({"_id": document_id})
        return _to_entity(record) if record is not None else None

    async def list_by_org(self, org_id: str) -> list[Document]:
        documents = await self._connection.collection(DOCUMENTS)
        records = documents.find({"org_id": org_id}).sort("created_at", ASCENDING)
        return [_to_entity(record) async for record in records]

    async def count_by_org(self, org_id: str) -> int:
        documents = await self._connection.collection(DOCUMENTS)
        return int(await documents.count_documents({"org_id": org_id}))

    async def update_status(
        self, document_id: UUID, status: DocumentStatus, error_reason: str | None = None
    ) -> Document:
        condition: dict[str, Any] = {"_id": document_id}
        if status != DocumentStatus.DELETING:
            condition |= _NOT_DELETING
        return await self._update(
            condition,
            {"status": DocumentStatus(status).value, "error_reason": error_reason},
        )

    async def update_schema(
        self, document_id: UUID, org_id: str, schema_json: dict[str, Any]
    ) -> Document:
        return await self._update(
            {"_id": document_id, "org_id": org_id, **_NOT_DELETING},
            {"schema_json": to_json_text(schema_json)},
        )

    async def _update(self, condition: dict[str, Any], fields: dict[str, Any]) -> Document:
        """Check and write in one operation, which MongoDB makes atomic."""
        documents = await self._connection.collection(DOCUMENTS)
        record = await documents.find_one_and_update(
            condition, {"$set": fields}, return_document=ReturnDocument.AFTER
        )
        if record is None:
            raise DocumentNotFoundError(condition["_id"])
        return _to_entity(record)

    async def delete(self, document_id: UUID) -> None:
        """Delete the document, its column profiles and its rows.

        MongoDB has no cascade, so the document goes last: if a step fails, it
        is still there as `deleting`, and the delete can be repeated. The first
        step also stops every run of `RecordSets`, which then removes whatever
        it stores after its records were deleted here.
        """
        documents = await self._connection.collection(DOCUMENTS)
        marked = await documents.update_one(
            {"_id": document_id},
            {"$set": {"status": DocumentStatus.DELETING.value}, "$unset": {"record_sets": ""}},
        )
        if not marked.matched_count:
            raise DocumentNotFoundError(document_id)
        for name in DEPENDENT_COLLECTIONS:
            dependents = await self._connection.collection(name)
            await dependents.delete_many({"document_id": document_id})
        result = await documents.delete_one({"_id": document_id})
        if not result.deleted_count:  # A concurrent call was faster.
            raise DocumentNotFoundError(document_id)


@register_document_repository("mongo")
def _build_mongo_document_repository() -> IDocumentRepository:
    """Registry builder used by `RepositoryFactory.get_document_repository()`."""
    return MongoDocumentRepository(get_mongo_connection())
