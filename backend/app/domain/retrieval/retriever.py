"""`IRetriever` — the abstraction for finding the chunks relevant to a question."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from uuid import UUID

from app.domain.processing import ChunkFilter


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    """A chunk found for a query, with what is needed to cite its source.

    `page` is 1-indexed and only set for paginated sources. A higher `score`
    means more relevant; scores from different retrievers aren't comparable.
    """

    chunk_id: UUID
    document_id: UUID
    content: str
    source: str
    page: int | None
    score: float


class IRetriever(ABC):
    """Strategy interface for retrieval."""

    @abstractmethod
    async def retrieve(self, query: str, top_k: int, filters: ChunkFilter) -> list[RetrievedChunk]:
        """Return up to `top_k` chunks matching `filters`, most relevant first.

        `filters` is required because it carries the `org_id`: a retrieval that
        isn't scoped to one tenant can't be expressed.

        Raises:
            ValueError: if `query` is blank or `top_k` is less than 1.
            EmbeddingProviderError: if the query can't be embedded.
            VectorStoreError: if the search fails.
        """
