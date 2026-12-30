"""In-memory test doubles shared across test packages."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from app.domain.chat import (
    Conversation,
    ConversationHistory,
    ConversationNotFoundError,
    IConversationRepository,
    Message,
)
from app.domain.generation import ILLMProvider, LLMResponse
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
        current = self._documents.get(document_id)
        if current is None or (
            current.status is DocumentStatus.DELETING and status is not DocumentStatus.DELETING
        ):
            raise DocumentNotFoundError(document_id)
        updated = replace(current, status=status, error_reason=error_reason)
        self._documents[document_id] = updated
        self.status_history[document_id].append(status)
        return updated

    async def update_schema(
        self, document_id: UUID, org_id: str, schema_json: dict[str, Any]
    ) -> Document:
        current = self._documents.get(document_id)
        if (
            current is None
            or current.org_id != org_id
            or current.status is DocumentStatus.DELETING
        ):
            raise DocumentNotFoundError(document_id)
        updated = replace(current, schema_json=schema_json)
        self._documents[document_id] = updated
        return updated

    async def delete(self, document_id: UUID) -> None:
        if self._documents.pop(document_id, None) is None:
            raise DocumentNotFoundError(document_id)


class InMemoryConversationRepository(IConversationRepository):
    """`IConversationRepository` isolating orgs, but not users, as the interface says."""

    def __init__(self) -> None:
        self.conversations: dict[UUID, Conversation] = {}
        self.messages: dict[UUID, list[Message]] = {}

    async def create_conversation(self, conversation: Conversation) -> Conversation:
        self.conversations[conversation.id] = conversation
        self.messages[conversation.id] = []
        return conversation

    async def add_message(self, org_id: str, message: Message) -> Message:
        conversation = self._find(org_id, message.conversation_id)
        if conversation is None:
            raise ConversationNotFoundError(message.conversation_id)
        conversation.updated_at = datetime.now(UTC)
        self.messages[conversation.id].append(message)
        return message

    async def get_conversation(
        self, org_id: str, conversation_id: UUID
    ) -> ConversationHistory | None:
        conversation = self._find(org_id, conversation_id)
        if conversation is None:
            return None
        return ConversationHistory(conversation, list(self.messages[conversation_id]))

    async def list_conversations(self, org_id: str, user_id: UUID) -> list[Conversation]:
        own = [
            c for c in self.conversations.values() if (c.org_id, c.user_id) == (org_id, user_id)
        ]
        return sorted(own, key=lambda c: c.updated_at, reverse=True)

    async def delete_conversation(self, org_id: str, conversation_id: UUID) -> None:
        if self._find(org_id, conversation_id) is None:
            raise ConversationNotFoundError(conversation_id)
        del self.conversations[conversation_id], self.messages[conversation_id]

    def _find(self, org_id: str, conversation_id: UUID) -> Conversation | None:
        conversation = self.conversations.get(conversation_id)
        return conversation if conversation and conversation.org_id == org_id else None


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

    async def list_documents(self, org_id: str) -> dict[UUID, str]:
        return {
            chunk.document_id: chunk.source
            for chunk, _ in self.stored.values()
            if chunk.org_id == org_id
        }


class StreamingLLM(ILLMProvider):
    """Streams `pieces` one by one, raising any that is an error.

    `may_continue` starts out set. Clear it to hold the stream after its first
    piece, as a model that is still generating would.
    """

    def __init__(self, *pieces: str | Exception, tokens_used: int | None = 150) -> None:
        self.pieces = pieces
        self.tokens_used = tokens_used
        self.prompts: list[str] = []
        self.may_continue = asyncio.Event()
        self.may_continue.set()
        self.completed = False
        self.stopped = asyncio.Event()

    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        raise NotImplementedError("A streamed answer must not use the blocking call")

    async def stream(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> AsyncGenerator[str | LLMResponse, None]:
        self.prompts.append(prompt)
        text = ""
        try:
            for index, piece in enumerate(self.pieces):
                if index:
                    await self.may_continue.wait()
                if isinstance(piece, Exception):
                    raise piece
                text += piece
                yield piece
            self.completed = True
            yield LLMResponse(text, self.tokens_used)
        finally:
            self.stopped.set()


def parse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse a server-sent event stream strictly into `(event, data)` pairs."""
    assert body.endswith("\n\n"), "the last event is incomplete"
    events = []
    for block in body[:-2].split("\n\n"):
        event, data = block.split("\n")
        assert event.startswith("event: ") and data.startswith("data: ")
        events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events
