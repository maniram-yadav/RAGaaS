"""`SemanticRetriever` over a fake vector store returning canned results (STORY-020)."""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.domain.processing import (
    ChunkFilter,
    DocumentChunk,
    EmbeddingProviderError,
    IEmbeddingProvider,
    IVectorStore,
    ScoredChunk,
    VectorStoreError,
)
from app.domain.retrieval import IRetriever, RetrievedChunk, SemanticRetriever

QUERY_VECTOR = [0.1, 0.2, 0.3]
FILTERS = ChunkFilter(org_id="org-1", source="report.pdf")


@pytest.fixture
def embedder() -> AsyncMock:
    mock = AsyncMock(spec=IEmbeddingProvider)
    mock.embed_query.return_value = QUERY_VECTOR
    return mock


@pytest.fixture
def store() -> AsyncMock:
    mock = AsyncMock(spec=IVectorStore)
    mock.search.return_value = []
    return mock


@pytest.fixture
def retriever(embedder: AsyncMock, store: AsyncMock) -> SemanticRetriever:
    return SemanticRetriever(embedder, store)


def test_interface_is_abstract_and_exposes_only_retrieve() -> None:
    with pytest.raises(TypeError):
        IRetriever()  # type: ignore[abstract]
    assert IRetriever.__abstractmethods__ == {"retrieve"}


async def test_returns_ranked_chunks_with_source_metadata(
    retriever: SemanticRetriever, store: AsyncMock
) -> None:
    pdf = DocumentChunk(uuid4(), "org-1", 4, "Revenue grew 12%.", "report.pdf", page=3)
    txt = DocumentChunk(uuid4(), "org-1", 0, "Revenue notes.", "notes.txt")
    store.search.return_value = [ScoredChunk(pdf, 0.91), ScoredChunk(txt, 0.42)]

    results = await retriever.retrieve("How did revenue do?", 5, FILTERS)

    assert results == [
        RetrievedChunk(
            chunk_id=pdf.id,
            document_id=pdf.document_id,
            content="Revenue grew 12%.",
            source="report.pdf",
            page=3,
            score=0.91,
        ),
        RetrievedChunk(
            chunk_id=txt.id,
            document_id=txt.document_id,
            content="Revenue notes.",
            source="notes.txt",
            page=None,
            score=0.42,
        ),
    ]


async def test_searches_with_the_query_vector_top_k_and_filters(
    retriever: SemanticRetriever, embedder: AsyncMock, store: AsyncMock
) -> None:
    await retriever.retrieve("How did revenue do?", 5, FILTERS)

    embedder.embed_query.assert_awaited_once_with("How did revenue do?")
    store.search.assert_awaited_once_with(QUERY_VECTOR, 5, FILTERS)


async def test_no_matches_returns_an_empty_list(retriever: SemanticRetriever) -> None:
    assert await retriever.retrieve("anything", 5, FILTERS) == []


async def test_filters_cannot_be_omitted(retriever: SemanticRetriever, store: AsyncMock) -> None:
    with pytest.raises(TypeError):
        await retriever.retrieve("anything", 5)  # type: ignore[call-arg]
    store.search.assert_not_awaited()


@pytest.mark.parametrize(("query", "top_k"), [("", 5), (" \n", 5), ("ok", 0), ("ok", -1)])
async def test_invalid_input_is_rejected_before_embedding(
    retriever: SemanticRetriever, embedder: AsyncMock, query: str, top_k: int
) -> None:
    with pytest.raises(ValueError):
        await retriever.retrieve(query, top_k, FILTERS)
    embedder.embed_query.assert_not_awaited()


async def test_provider_and_store_errors_propagate(
    retriever: SemanticRetriever, embedder: AsyncMock, store: AsyncMock
) -> None:
    store.search.side_effect = VectorStoreError("down")
    with pytest.raises(VectorStoreError):
        await retriever.retrieve("anything", 5, FILTERS)

    embedder.embed_query.side_effect = EmbeddingProviderError("down")
    with pytest.raises(EmbeddingProviderError):
        await retriever.retrieve("anything", 5, FILTERS)
