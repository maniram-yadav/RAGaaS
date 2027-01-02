"""Real databases, Redis, Qdrant and storage servers, from the fixtures of the integration tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import redis.asyncio as redis

from tests.integration.db.mongo.conftest import (  # noqa: F401 (fixtures)
    mongo_client,
    mongo_connection,
    mongo_uri,
)
from tests.integration.db.postgres.conftest import (  # noqa: F401 (fixtures)
    _postgres_env,
    fresh_global_postgres_sessionmaker_cache,
    postgres_container,
    postgres_sessionmaker,
)
from tests.integration.safety.conftest import (  # noqa: F401 (fixtures)
    redis_client,
    redis_container,
)
from tests.integration.storage.conftest import (  # noqa: F401 (fixtures)
    azure_client,
    azure_endpoint,
    gcs_client,
    gcs_credentials_file,
    gcs_endpoint,
    s3_admin,
    s3_client_provider,
    s3_endpoint,
    s3_env,
)
from tests.integration.vectorstore.conftest import (  # noqa: F401 (fixtures)
    qdrant_client,
    qdrant_url,
    store,
)


@pytest.fixture
async def unreachable_redis() -> AsyncIterator[redis.Redis]:
    """A client of a Redis that isn't there."""
    client = redis.from_url("redis://127.0.0.1:1/0", decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()
