"""A real MongoDB via `testcontainers`: a standalone server of the version in
`docker-compose.yml`, so nothing here can rely on a replica set.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from app.infrastructure.db.mongo.connection import MongoConnection
from tests.services import mongo_server


@pytest.fixture(scope="module")
def mongo_uri() -> Iterator[str]:
    with mongo_server() as url:
        yield url


@pytest.fixture
async def mongo_client(mongo_uri: str) -> AsyncIterator[AsyncIOMotorClient[dict[str, Any]]]:
    """A client bound to the current test's event loop."""
    client: AsyncIOMotorClient[dict[str, Any]] = AsyncIOMotorClient(mongo_uri)
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def mongo_connection(mongo_client: AsyncIOMotorClient[dict[str, Any]]) -> MongoConnection:
    """An empty database for each test."""
    return MongoConnection(mongo_client, f"test-{uuid4().hex}")
