"""What is particular to `QdrantVectorStore`, against a live Qdrant.

The rest of it is the contract in `tests/contract/test_vector_store.py`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest

from app.core.config import ConfigService
from app.core.settings import Settings
from app.core.vector_store_factory import VectorStoreFactory
from app.domain.processing import ChunkFilter, DocumentChunk, ScoredChunk
from app.infrastructure.vectorstore import qdrant
from app.infrastructure.vectorstore.qdrant import QdrantVectorStore

ORG = "org-1"
X = [1.0, 0.0, 0.0]
Y = [0.0, 1.0, 0.0]


def _chunk(document_id: UUID) -> DocumentChunk:
    return DocumentChunk(document_id, ORG, 0, "content", "report.pdf")


def _found(results: list[ScoredChunk]) -> list[DocumentChunk]:
    return [result.chunk for result in results]


async def test_scores_are_cosine_similarities(store: QdrantVectorStore) -> None:
    same, orthogonal = _chunk(uuid4()), _chunk(uuid4())
    await store.upsert([orthogonal, same], [Y, [5.0, 0.0, 0.0]])

    results = await store.search(X, 2, ChunkFilter(org_id=ORG))

    assert _found(results) == [same, orthogonal]
    assert [result.score for result in results] == pytest.approx([1.0, 0.0])


@pytest.fixture
async def _settings_point_at_qdrant(
    qdrant_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[None]:
    settings = Settings(_env_file=None, qdrant_url=qdrant_url, qdrant_api_key="")
    monkeypatch.setattr(qdrant, "get_settings", lambda: settings)
    qdrant.get_qdrant_client.cache_clear()
    yield
    await qdrant.get_qdrant_client().close()
    qdrant.get_qdrant_client.cache_clear()


async def test_factory_built_store_round_trips(_settings_point_at_qdrant: None) -> None:
    config = ConfigService(
        collection=None, settings=Settings(_env_file=None, vectorstore_active="qdrant")
    )
    store = await VectorStoreFactory(config).get()
    chunk = _chunk(uuid4())

    await store.upsert([chunk], [X])

    assert _found(await store.search(X, 1, ChunkFilter(org_id=ORG))) == [chunk]
