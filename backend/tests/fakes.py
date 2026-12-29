"""In-memory test doubles shared across test packages."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.ingestion.repository import IDocumentRepository


class InMemoryDocumentRepository(IDocumentRepository):
    """`IDocumentRepository` that also records every status a document went through."""

    def __init__(self) -> None:
        self._documents: dict[UUID, Document] = {}
        self.status_history: dict[UUID, list[DocumentStatus]] = {}

    async def create(self, document: Document) -> Document:
        self._documents[document.id] = document
        self.status_history[document.id] = [document.status]
        return document

    async def get_by_id(self, document_id: UUID) -> Document | None:
        return self._documents.get(document_id)

    async def list_by_org(self, org_id: str) -> list[Document]:
        return [d for d in self._documents.values() if d.org_id == org_id]

    async def update_status(self, document_id: UUID, status: DocumentStatus) -> Document:
        if document_id not in self._documents:
            raise DocumentNotFoundError(document_id)
        updated = replace(self._documents[document_id], status=status)
        self._documents[document_id] = updated
        self.status_history[document_id].append(status)
        return updated

    async def delete(self, document_id: UUID) -> None:
        if self._documents.pop(document_id, None) is None:
            raise DocumentNotFoundError(document_id)
