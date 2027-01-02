"""Shared fixtures for vector store integration tests — a real Qdrant via
`testcontainers`, on the same image version as `docker-compose.yml`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import pytest
from qdrant_client import AsyncQdrantClient

from app.infrastructure.vectorstore.qdrant import QdrantVectorStore
from tests.services import qdrant_server


@pytest.fixture(scope="module")
def qdrant_url() -> Iterator[str]:
    with qdrant_server() as url:
        yield url


@pytest.fixture
async def qdrant_client(qdrant_url: str) -> AsyncIterator[AsyncQdrantClient]:
    """A client bound to the current test's event loop."""
    client = AsyncQdrantClient(url=qdrant_url)
    try:
        yield client
    finally:
        await client.close()


@pytest.fixture
def store(qdrant_client: AsyncQdrantClient) -> QdrantVectorStore:
    """A store on its own, not yet created, collection."""
    return QdrantVectorStore(qdrant_client, collection=f"test-{uuid4()}")
