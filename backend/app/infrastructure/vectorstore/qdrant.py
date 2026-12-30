"""`QdrantVectorStore` — `IVectorStore` backed by Qdrant.

Self-registers under `"qdrant"` in `app.core.vector_store_factory`.

All tenants share one collection. Every point carries its `org_id`, and every
search and delete filters on it. Points made from a spreadsheet row also carry
their `kind`, `table_name` and `row_index`; points without a `kind` are text.
"""

from __future__ import annotations

from collections.abc import Awaitable
from functools import lru_cache
from typing import Any, TypeVar
from uuid import UUID

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import (
    ApiException,
    ResponseHandlingException,
    UnexpectedResponse,
)

from app.core.settings import get_settings
from app.core.vector_store_factory import register_vector_store
from app.domain.processing.chunking import ChunkKind, DocumentChunk, TableRowRef
from app.domain.processing.embedding import Vector
from app.domain.processing.errors import VectorDimensionMismatchError, VectorStoreError
from app.domain.processing.vector_store import ChunkFilter, IVectorStore, ScoredChunk

COLLECTION_NAME = "document_chunks"

#: Points per request. Qdrant rejects request bodies over 32 MB, and a
#: 1536-dimensional vector takes roughly 20-35 KB as JSON.
_BATCH_SIZE = 256

#: Points per page when listing; only two payload fields are fetched.
_SCROLL_PAGE_SIZE = 1000

_TIMEOUT_SECONDS = 30

_T = TypeVar("_T")


class _QdrantRequestError(VectorStoreError):
    """A failed request, keeping the HTTP status so callers can react to it."""

    def __init__(self, reason: str, status: int | None) -> None:
        super().__init__(f"Qdrant request failed: {reason}")
        self.status = status


class QdrantVectorStore(IVectorStore):
    """Stores chunks as Qdrant points, using cosine similarity.

    The collection is created on the first upsert, sized to that vector.
    """

    def __init__(self, client: AsyncQdrantClient, collection: str = COLLECTION_NAME) -> None:
        self._client = client
        self._collection = collection

    async def upsert(self, chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
        if len(chunks) != len(vectors):
            raise ValueError(f"Got {len(chunks)} chunks but {len(vectors)} vectors")
        if not chunks:
            return

        # Check every vector up front so a bad one can't leave a partial write.
        expected = await self._ensure_collection(len(vectors[0]))
        for vector in vectors:
            _check_dimension(vector, expected)

        points = [
            models.PointStruct(id=str(chunk.id), vector=vector, payload=_to_payload(chunk))
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        for start in range(0, len(points), _BATCH_SIZE):
            await _translate_errors(
                self._client.upsert(self._collection, points[start : start + _BATCH_SIZE])
            )

    async def search(
        self, query_vector: Vector, top_k: int, filters: ChunkFilter
    ) -> list[ScoredChunk]:
        if top_k < 1:
            raise ValueError(f"top_k must be at least 1, got {top_k}")
        try:
            response = await _translate_errors(
                self._client.query_points(
                    self._collection,
                    query=query_vector,
                    query_filter=_to_qdrant_filter(filters),
                    limit=top_k,
                    with_payload=True,
                )
            )
        except _QdrantRequestError as exc:
            if exc.status == 404:  # nothing has been stored yet
                return []
            if exc.status == 400:
                stored_dimension = await self._stored_dimension()
                if stored_dimension is not None:
                    _check_dimension(query_vector, stored_dimension)
            raise
        return [
            ScoredChunk(chunk=_to_chunk(point.payload or {}), score=point.score)
            for point in response.points
        ]

    async def delete(self, doc_id: UUID, org_id: str) -> None:
        selector = models.FilterSelector(
            filter=_to_qdrant_filter(ChunkFilter(org_id=org_id, doc_id=doc_id, kind=None))
        )
        try:
            await _translate_errors(self._client.delete(self._collection, selector))
        except _QdrantRequestError as exc:
            if exc.status != 404:  # 404: nothing has been stored yet
                raise

    async def list_documents(self, org_id: str) -> dict[UUID, str]:
        documents: dict[UUID, str] = {}
        offset: Any = None
        while True:
            try:
                points, offset = await _translate_errors(
                    self._client.scroll(
                        self._collection,
                        scroll_filter=_to_qdrant_filter(ChunkFilter(org_id=org_id, kind=None)),
                        limit=_SCROLL_PAGE_SIZE,
                        offset=offset,
                        with_payload=["doc_id", "source"],
                    )
                )
            except _QdrantRequestError as exc:
                if exc.status == 404:  # nothing has been stored yet
                    return {}
                raise
            for point in points:
                payload = point.payload or {}
                documents[UUID(payload["doc_id"])] = payload["source"]
            if offset is None:
                return documents

    async def _ensure_collection(self, dimension: int) -> int:
        """Create the collection if needed and return its vector dimension."""
        stored_dimension = await self._stored_dimension()
        if stored_dimension is not None:
            return stored_dimension
        try:
            await _translate_errors(
                self._client.create_collection(
                    self._collection,
                    vectors_config=models.VectorParams(
                        size=dimension, distance=models.Distance.COSINE
                    ),
                )
            )
        except _QdrantRequestError as exc:
            if exc.status != 409:
                raise
            # Another worker created it first, possibly with another dimension.
            return await self._stored_dimension() or dimension
        # The two fields searches and deletes filter on most.
        for field, is_tenant in (("org_id", True), ("doc_id", False)):
            await _translate_errors(
                self._client.create_payload_index(
                    self._collection,
                    field_name=field,
                    field_schema=models.KeywordIndexParams(
                        type=models.KeywordIndexType.KEYWORD, is_tenant=is_tenant
                    ),
                )
            )
        return dimension

    async def _stored_dimension(self) -> int | None:
        """Return the collection's vector dimension, or `None` if it doesn't exist."""
        try:
            info = await _translate_errors(self._client.get_collection(self._collection))
        except _QdrantRequestError as exc:
            if exc.status == 404:
                return None
            raise
        params = info.config.params.vectors
        if not isinstance(params, models.VectorParams):
            raise VectorStoreError(
                f"Qdrant collection {self._collection!r} has an unexpected vector layout"
            )
        return params.size


def _check_dimension(vector: Vector, expected: int) -> None:
    if len(vector) != expected:
        raise VectorDimensionMismatchError(expected=expected, actual=len(vector))


def _to_payload(chunk: DocumentChunk) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "org_id": chunk.org_id,
        "doc_id": str(chunk.document_id),
        "chunk_id": str(chunk.id),
        "index": chunk.index,
        "content": chunk.content,
        "source": chunk.source,
        "page": chunk.page,
    }
    if chunk.row is not None:
        payload |= {
            "kind": chunk.kind.value,
            "table_name": chunk.row.table_name,
            "row_index": chunk.row.index,
        }
    return payload


def _to_chunk(payload: dict[str, Any]) -> DocumentChunk:
    # `chunk_id` isn't read back: `DocumentChunk.id` derives it from doc id + index.
    return DocumentChunk(
        document_id=UUID(payload["doc_id"]),
        org_id=payload["org_id"],
        index=payload["index"],
        content=payload["content"],
        source=payload["source"],
        page=payload["page"],
        row=TableRowRef(payload["table_name"], payload["row_index"])
        if payload.get("kind") == ChunkKind.TABLE_ROW.value
        else None,
    )


def _to_qdrant_filter(filters: ChunkFilter) -> models.Filter:
    """Require every field set on `filters` to match; `org_id` always is."""
    wanted: dict[str, str | int | None] = {
        "org_id": filters.org_id,
        "doc_id": str(filters.doc_id) if filters.doc_id is not None else None,
        "chunk_id": str(filters.chunk_id) if filters.chunk_id is not None else None,
        "source": filters.source,
        "page": filters.page,
        "table_name": filters.table_name,
    }
    is_row = _matches("kind", ChunkKind.TABLE_ROW.value)
    must = [_matches(key, value) for key, value in wanted.items() if value is not None]
    if filters.kind is ChunkKind.TABLE_ROW:
        must.append(is_row)
    # Text is what isn't a row: chunks stored before there were rows have no `kind`.
    return models.Filter(
        must=must, must_not=[is_row] if filters.kind is ChunkKind.TEXT else None
    )


def _matches(key: str, value: str | int) -> models.Condition:
    return models.FieldCondition(key=key, match=models.MatchValue(value=value))


async def _translate_errors(call: Awaitable[_T]) -> _T:
    """Await `call`, converting client errors to `VectorStoreError`.

    The response body is dropped because it may echo stored content. Raising
    outside the `except` block keeps the original exception out of
    `__context__`, so it can't reach a logged traceback either.
    """
    try:
        return await call
    except UnexpectedResponse as exc:
        reason, status = f"status={exc.status_code}", exc.status_code
    except ResponseHandlingException as exc:
        reason, status = type(exc.source).__name__, None
    except ApiException as exc:
        reason, status = type(exc).__name__, None
    raise _QdrantRequestError(reason, status)


@lru_cache
def get_qdrant_client() -> AsyncQdrantClient:
    """Return the process-wide client, so its connections are pooled."""
    settings = get_settings()
    return AsyncQdrantClient(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key or None,
        timeout=_TIMEOUT_SECONDS,
    )


@register_vector_store("qdrant")
def _build_qdrant_vector_store(_vectorstore_section: dict[str, Any]) -> IVectorStore:
    """Registry builder: URL and API key come from the env layer."""
    return QdrantVectorStore(get_qdrant_client())
