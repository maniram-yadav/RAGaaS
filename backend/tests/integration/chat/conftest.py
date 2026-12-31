"""Real Postgres, Redis and Qdrant for the chat flow.

Postgres and Redis come from the document upload suite's fixtures.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest
from testcontainers.qdrant import QdrantContainer

from app.core.settings import get_settings
from app.infrastructure.auth.redis_token_blacklist import get_redis_client
from app.infrastructure.vectorstore.qdrant import get_qdrant_client
from tests.fakes import FakeModerationProvider
from tests.integration.documents.conftest import (  # noqa: F401 (fixtures)
    _infra_env,
    fresh_postgres_sessionmaker_cache,
    postgres_container,
    redis_container,
    token_blacklist,
    user_repository,
)


@pytest.fixture(scope="module")
def _qdrant_env(_infra_env: None) -> Iterator[None]:  # noqa: F811
    """Point bootstrap `Settings` at a real Qdrant."""
    with (
        QdrantContainer("qdrant/qdrant:v1.11.0") as container,
        pytest.MonkeyPatch.context() as patch,
    ):
        patch.setenv("QDRANT_URL", f"http://{container.rest_host_address}")
        patch.setenv("QDRANT_API_KEY", "")
        get_settings.cache_clear()
        yield
    get_settings.cache_clear()


@pytest.fixture
def moderation() -> FakeModerationProvider:
    """Replaces the real provider, which is an external service."""
    return FakeModerationProvider()


@pytest.fixture
async def fresh_redis_client_cache(_infra_env: None) -> AsyncIterator[None]:  # noqa: F811
    """Let the rate limiter use a client bound to the current test's event loop."""
    get_redis_client.cache_clear()
    try:
        yield
    finally:
        if get_redis_client.cache_info().currsize:
            await get_redis_client().aclose()
        get_redis_client.cache_clear()


@pytest.fixture
async def fresh_qdrant_client_cache(_qdrant_env: None) -> AsyncIterator[None]:
    """Let the factory-built store use a client bound to the current test's event loop."""
    get_qdrant_client.cache_clear()
    try:
        yield
    finally:
        if get_qdrant_client.cache_info().currsize:
            await get_qdrant_client().close()
        get_qdrant_client.cache_clear()
