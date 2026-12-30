"""`IVectorStore` — the abstraction for storing and searching chunk vectors.

Lives next to `DocumentChunk` because the processing pipeline writes to it;
retrieval only reads. Concrete implementations live in
`app.infrastructure.vectorstore` and are resolved via
`app.core.vector_store_factory.VectorStoreFactory`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from uuid import UUID

from app.domain.processing.chunking import ChunkKind, DocumentChunk
from app.domain.processing.embedding import Vector


@dataclass(frozen=True, slots=True)
class ChunkFilter:
    """Which chunks a search may return; every field that is set must match.

    `org_id` is required, so a search that isn't scoped to one tenant can't be
    expressed.

    Rows of spreadsheets are only found if `kind` asks for them. Among passages
    of text they would crowd out other documents, and a few similar rows can't
    answer a question about a whole table. `kind=None` matches every chunk.
    """

    org_id: str
    doc_id: UUID | None = None
    chunk_id: UUID | None = None
    source: str | None = None
    page: int | None = None
    kind: ChunkKind | None = ChunkKind.TEXT
    # The sheet of a workbook. A CSV file's only table has no name to filter by.
    table_name: str | None = None

    def __post_init__(self) -> None:
        if not self.org_id:
            raise ValueError("ChunkFilter needs a non-empty org_id")


@dataclass(frozen=True, slots=True)
class ScoredChunk:
    """A stored chunk and its similarity to the query (higher is closer)."""

    chunk: DocumentChunk
    score: float


class IVectorStore(ABC):
    """Strategy interface for vector persistence and similarity search.

    All methods raise `app.domain.processing.errors.VectorStoreError` when the
    store fails, never a vendor SDK exception.
    """

    @abstractmethod
    async def upsert(self, chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
        """Store each chunk with the vector at the same position in `vectors`.

        A chunk whose id is already stored is overwritten.

        Raises:
            ValueError: if the two lists differ in length.
            VectorDimensionMismatchError: if a vector's length differs from
                that of the vectors already stored.
        """

    @abstractmethod
    async def search(
        self, query_vector: Vector, top_k: int, filters: ChunkFilter
    ) -> list[ScoredChunk]:
        """Return up to `top_k` chunks matching `filters`, most similar first.

        Raises:
            ValueError: if `top_k` is less than 1.
            VectorDimensionMismatchError: if `query_vector`'s length differs
                from that of the stored vectors.
        """

    @abstractmethod
    async def delete(self, doc_id: UUID, org_id: str) -> None:
        """Delete all chunks of `org_id`'s document `doc_id`, of every kind.

        A no-op if there are none.
        """

    @abstractmethod
    async def list_documents(self, org_id: str) -> dict[UUID, str]:
        """Return the id and source name of every document `org_id` has chunks of, of any kind."""
