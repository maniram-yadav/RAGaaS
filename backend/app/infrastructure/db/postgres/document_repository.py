"""`PostgresDocumentRepository` — the first concrete `IDocumentRepository`.

Follows the exact pattern established by `PostgresUserRepository` (STORY-004).
Self-registers under the `"postgres"` key in `app.core.repository_factory`'s
`DOCUMENT_REPOSITORY_REGISTRY` on import (Open/Closed: `RepositoryFactory`
never needs an `if/elif` branch added for this backend — it just imports this
module once, listed in `_DOCUMENT_REPOSITORY_MODULES`) — this wiring is
STORY-010's scope (the upload endpoint is the first consumer).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_document_repository
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.ingestion.repository import IDocumentRepository
from app.infrastructure.db.postgres.models import DocumentModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker


def _to_entity(row: DocumentModel) -> Document:
    return Document(
        id=row.id,
        org_id=row.org_id,
        filename=row.filename,
        file_type=row.file_type,
        storage_uri=row.storage_uri,
        schema_json=row.schema_json,
        status=DocumentStatus(row.status),
        error_reason=row.error_reason,
        uploaded_by=row.uploaded_by,
        created_at=row.created_at,
    )


class PostgresDocumentRepository(IDocumentRepository):
    """SQLAlchemy 2.0 async implementation of `IDocumentRepository` (Postgres)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def create(self, document: Document) -> Document:
        async with self._sessionmaker() as session:
            row = DocumentModel(
                id=document.id,
                org_id=document.org_id,
                filename=document.filename,
                file_type=document.file_type,
                storage_uri=document.storage_uri,
                schema_json=document.schema_json,
                status=DocumentStatus(document.status).value,
                error_reason=document.error_reason,
                uploaded_by=document.uploaded_by,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _to_entity(row)

    async def get_by_id(self, document_id: UUID) -> Document | None:
        async with self._sessionmaker() as session:
            row = await session.get(DocumentModel, document_id)
            return _to_entity(row) if row is not None else None

    async def list_by_org(self, org_id: str) -> list[Document]:
        async with self._sessionmaker() as session:
            result = await session.execute(
                select(DocumentModel)
                .where(DocumentModel.org_id == org_id)
                .order_by(DocumentModel.created_at)
            )
            return [_to_entity(row) for row in result.scalars().all()]

    async def count_by_org(self, org_id: str) -> int:
        async with self._sessionmaker() as session:
            statement = select(func.count(DocumentModel.id)).where(DocumentModel.org_id == org_id)
            return await session.scalar(statement) or 0

    async def update_status(
        self, document_id: UUID, status: DocumentStatus, error_reason: str | None = None
    ) -> Document:
        # One statement, so a concurrent delete can't slip in between a check
        # and the write.
        statement = (
            update(DocumentModel)
            .where(DocumentModel.id == document_id)
            .values(status=DocumentStatus(status).value, error_reason=error_reason)
            .returning(DocumentModel)
        )
        if status != DocumentStatus.DELETING:
            statement = statement.where(DocumentModel.status != DocumentStatus.DELETING.value)
        async with self._sessionmaker() as session:
            row = (await session.scalars(statement)).one_or_none()
            if row is None:
                raise DocumentNotFoundError(document_id)
            await session.commit()
            return _to_entity(row)

    async def update_schema(
        self, document_id: UUID, org_id: str, schema_json: dict[str, Any]
    ) -> Document:
        statement = (
            update(DocumentModel)
            .where(
                DocumentModel.id == document_id,
                DocumentModel.org_id == org_id,
                DocumentModel.status != DocumentStatus.DELETING.value,
            )
            .values(schema_json=schema_json)
            .returning(DocumentModel)
        )
        async with self._sessionmaker() as session:
            row = (await session.scalars(statement)).one_or_none()
            if row is None:
                raise DocumentNotFoundError(document_id)
            await session.commit()
            return _to_entity(row)

    async def delete(self, document_id: UUID) -> None:
        async with self._sessionmaker() as session:
            row = await session.get(DocumentModel, document_id)
            if row is None:
                raise DocumentNotFoundError(document_id)
            await session.delete(row)
            await session.commit()


@register_document_repository("postgres")
def _build_postgres_document_repository() -> IDocumentRepository:
    """Registry builder used by `RepositoryFactory.get_document_repository()`."""
    return PostgresDocumentRepository(get_postgres_sessionmaker())
