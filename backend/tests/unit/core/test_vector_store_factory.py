"""`VectorStoreFactory`: config-driven, registry-based resolution."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

# Self-register "qdrant" before the fixture below snapshots the registry.
import app.infrastructure.vectorstore.qdrant  # noqa: F401
from app.core.config import ConfigService
from app.core.settings import Settings
from app.core.vector_store_factory import (
    VECTOR_STORE_REGISTRY,
    VectorStoreFactory,
    register_vector_store,
)
from app.domain.processing import ChunkFilter, DocumentChunk, IVectorStore, ScoredChunk, Vector
from app.infrastructure.vectorstore.qdrant import QdrantVectorStore


class _FakeStore(IVectorStore):
    async def upsert(self, chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
        return None

    async def search(
        self, query_vector: Vector, top_k: int, filters: ChunkFilter
    ) -> list[ScoredChunk]:
        return []

    async def delete(self, doc_id: UUID, org_id: str) -> None:
        return None

    async def list_documents(self, org_id: str) -> dict[UUID, str]:
        return {}


class _FakeCollection:
    """A `system_config` collection holding one document."""

    def __init__(self, document: dict[str, Any]) -> None:
        self._document = document

    async def find_one(self, _filter: dict[str, Any], /) -> dict[str, Any]:
        return self._document

    async def update_one(
        self, _filter: dict[str, Any], update: dict[str, Any], /, upsert: bool = False
    ) -> None:
        self._document.update(update["$set"])


def _config(vectorstore: dict[str, Any] | None = None, env_active: str = "qdrant") -> ConfigService:
    collection = None if vectorstore is None else _FakeCollection({"vectorstore": vectorstore})
    return ConfigService(
        collection=collection, settings=Settings(_env_file=None, vectorstore_active=env_active)
    )


@pytest.fixture(autouse=True)
def _restore_registry() -> Iterator[None]:
    original = dict(VECTOR_STORE_REGISTRY)
    yield
    VECTOR_STORE_REGISTRY.clear()
    VECTOR_STORE_REGISTRY.update(original)


@pytest.mark.asyncio
async def test_get_returns_the_store_configured_in_mongo() -> None:
    factory = VectorStoreFactory(_config({"active": "qdrant"}, env_active="ignored"))

    assert isinstance(await factory.get(), QdrantVectorStore)


@pytest.mark.asyncio
@pytest.mark.parametrize("vectorstore", [None, {"unrelated_key": 1}])
async def test_get_uses_the_env_default_when_mongo_does_not_set_active(
    vectorstore: dict[str, Any] | None,
) -> None:
    factory = VectorStoreFactory(_config(vectorstore, env_active="qdrant"))

    assert isinstance(await factory.get(), QdrantVectorStore)


@pytest.mark.asyncio
async def test_new_store_needs_only_a_registry_entry_and_follows_config_changes() -> None:
    register_vector_store("fake")(lambda _section: _FakeStore())
    config = _config({"active": "qdrant"})
    factory = VectorStoreFactory(config)
    assert isinstance(await factory.get(), QdrantVectorStore)

    await config.set("vectorstore", {"active": "fake"})

    assert isinstance(await factory.get(), _FakeStore)


@pytest.mark.asyncio
async def test_unregistered_store_raises() -> None:
    with pytest.raises(ValueError, match="does-not-exist"):
        await VectorStoreFactory(_config({"active": "does-not-exist"})).get()
