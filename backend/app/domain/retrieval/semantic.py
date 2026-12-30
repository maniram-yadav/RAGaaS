"""`SemanticRetriever` — retrieval by embedding similarity (plan §4.3)."""

from __future__ import annotations

from app.domain.processing import ChunkFilter, IEmbeddingProvider, IVectorStore, ScoredChunk
from app.domain.retrieval.retriever import IRetriever, RetrievedChunk


class SemanticRetriever(IRetriever):
    """Embeds the query and returns the most similar stored chunks.

    `embedding_provider` must be the provider and model the stored chunks were
    embedded with, or the scores are meaningless.
    """

    def __init__(self, embedding_provider: IEmbeddingProvider, vector_store: IVectorStore) -> None:
        self._embedding_provider = embedding_provider
        self._vector_store = vector_store

    async def retrieve(self, query: str, top_k: int, filters: ChunkFilter) -> list[RetrievedChunk]:
        # Checked before the embedding request, which costs money.
        if not query.strip():
            raise ValueError("query must not be blank")
        if top_k < 1:
            raise ValueError(f"top_k must be at least 1, got {top_k}")

        query_vector = await self._embedding_provider.embed_query(query)
        results = await self._vector_store.search(query_vector, top_k, filters)
        return [_to_retrieved_chunk(result) for result in results]


def _to_retrieved_chunk(result: ScoredChunk) -> RetrievedChunk:
    chunk = result.chunk
    return RetrievedChunk(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        content=chunk.content,
        source=chunk.source,
        page=chunk.page,
        score=result.score,
    )
