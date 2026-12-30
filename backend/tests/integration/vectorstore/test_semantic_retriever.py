"""`SemanticRetriever` over a live Qdrant (STORY-020): ranking and tenant scoping."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.domain.processing import ChunkFilter, DocumentChunk
from app.domain.retrieval import SemanticRetriever
from app.infrastructure.vectorstore.qdrant import QdrantVectorStore
from tests.fakes import FakeEmbeddingProvider


async def test_returns_only_the_tenants_chunks_best_match_first(store: QdrantVectorStore) -> None:
    embedder = FakeEmbeddingProvider()
    match = DocumentChunk(uuid4(), "org-1", 0, "the question", "report.pdf", page=2)
    other = DocumentChunk(uuid4(), "org-1", 0, "something else", "notes.txt")
    foreign = DocumentChunk(uuid4(), "org-2", 0, "the question", "secret.pdf", page=1)
    chunks = [other, foreign, match]
    await store.upsert(chunks, await embedder.embed_documents([c.content for c in chunks]))

    results = await SemanticRetriever(embedder, store).retrieve(
        "the question", 10, ChunkFilter(org_id="org-1")
    )

    assert [(r.chunk_id, r.source, r.page) for r in results] == [
        (match.id, "report.pdf", 2),
        (other.id, "notes.txt", None),
    ]
    assert results[0].score == pytest.approx(1.0)
    assert results[0].score > results[1].score
