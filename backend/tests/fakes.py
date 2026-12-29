"""In-memory test doubles shared across test packages."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from uuid import UUID

from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing import (
    ChunkFilter,
    DocumentChunk,
    IEmbeddingProvider,
    IVectorStore,
    ScoredChunk,
    Vector,
)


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

    async def update_status(
        self, document_id: UUID, status: DocumentStatus, error_reason: str | None = None
    ) -> Document:
        if document_id not in self._documents:
            raise DocumentNotFoundError(document_id)
        updated = replace(self._documents[document_id], status=status, error_reason=error_reason)
        self._documents[document_id] = updated
        self.status_history[document_id].append(status)
        return updated

    async def delete(self, document_id: UUID) -> None:
        if self._documents.pop(document_id, None) is None:
            raise DocumentNotFoundError(document_id)


class FakeEmbeddingProvider(IEmbeddingProvider):
    """Offline provider: equal texts get equal vectors, different texts different ones."""

    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        return [self._embed(text) for text in texts]

    async def embed_query(self, text: str) -> Vector:
        return self._embed(text)

    @staticmethod
    def _embed(text: str) -> Vector:
        return [byte / 255 - 0.5 for byte in hashlib.sha256(text.encode()).digest()]


class InMemoryVectorStore(IVectorStore):
    """`IVectorStore` holding `(chunk, vector)` pairs by chunk id."""

    def __init__(self) -> None:
        self.stored: dict[UUID, tuple[DocumentChunk, Vector]] = {}

    def chunks_of(self, document_id: UUID) -> list[DocumentChunk]:
        chunks = [chunk for chunk, _ in self.stored.values() if chunk.document_id == document_id]
        return sorted(chunks, key=lambda chunk: chunk.index)

    async def upsert(self, chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
        for chunk, vector in zip(chunks, vectors, strict=True):
            self.stored[chunk.id] = (chunk, vector)

    async def search(
        self, query_vector: Vector, top_k: int, filters: ChunkFilter
    ) -> list[ScoredChunk]:
        raise NotImplementedError("Ingestion never searches")

    async def delete(self, doc_id: UUID, org_id: str) -> None:
        self.stored = {
            chunk_id: (chunk, vector)
            for chunk_id, (chunk, vector) in self.stored.items()
            if (chunk.document_id, chunk.org_id) != (doc_id, org_id)
        }
