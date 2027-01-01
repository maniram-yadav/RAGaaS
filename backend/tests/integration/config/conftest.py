"""The backend as it runs in production, over real databases, Redis and an S3 server.

Nothing about configuration is replaced: requests go through the process-wide
`ConfigService` and factories.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient
from testcontainers.redis import RedisContainer

from app.api.documents import get_document_processing_enqueuer
from app.core import config
from app.core.config import ConfigService, get_config_service
from app.core.embedding_provider_factory import get_embedding_provider_factory
from app.core.llm_provider_factory import get_llm_provider_factory
from app.core.moderation_provider_factory import get_moderation_provider_factory
from app.core.repository_factory import get_repository_factory
from app.core.settings import get_settings
from app.core.storage_factory import get_storage_factory
from app.core.vector_store_factory import get_vector_store_factory
from app.infrastructure.auth.redis_token_blacklist import get_redis_client, get_token_blacklist
from app.infrastructure.db.mongo.connection import get_mongo_connection
from app.infrastructure.vectorstore.qdrant import get_qdrant_client
from app.main import app
from tests.integration.db.mongo.conftest import mongo_client, mongo_uri  # noqa: F401 (fixtures)
from tests.integration.db.postgres.conftest import (  # noqa: F401 (fixtures)
    _postgres_env,
    fresh_global_postgres_sessionmaker_cache,
    postgres_container,
)
from tests.integration.storage.conftest import (  # noqa: F401 (fixtures)
    s3_admin,
    s3_endpoint,
    s3_env,
)
from tests.unit.core.test_config import FakeClock

_SINGLETONS: tuple[Callable[[], Any], ...] = (
    config._create_config_service,
    get_settings,
    get_repository_factory,
    get_storage_factory,
    get_llm_provider_factory,
    get_embedding_provider_factory,
    get_vector_store_factory,
    get_moderation_provider_factory,
    get_mongo_connection,
    get_qdrant_client,
    get_redis_client,
    get_token_blacklist,
)


def _forget_singletons() -> None:
    for singleton in _SINGLETONS:
        assert isinstance(singleton, type(lru_cache(lambda: None)))
        singleton.cache_clear()


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    with RedisContainer() as container:
        host, port = container.get_container_host_ip(), container.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"


@pytest.fixture
def local_directory(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
async def process(
    mongo_uri: str,  # noqa: F811
    redis_url: str,
    s3_admin: Any,  # noqa: F811
    fresh_global_postgres_sessionmaker_cache: None,  # noqa: F811
    local_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[None]:
    """A backend process that has just started, with an empty `system_config`."""
    for name, value in {
        "MONGO_URI": mongo_uri,
        "MONGO_DB": f"runtime-{uuid4().hex}",
        "REDIS_URL": redis_url,
        "LOCAL_STORAGE_BASE_PATH": str(local_directory),
        "APP_SECRET_KEY": "integration-test-secret",
        "OPENAI_API_KEY": "key-openai",
        "ANTHROPIC_API_KEY": "key-anthropic",
        "DB_ACTIVE": "postgres",
        "STORAGE_ACTIVE": "local",
        "LLM_ACTIVE": "openai",
        "CONFIG_CACHE_TTL_SECONDS": "30",
    }.items():
        monkeypatch.setenv(name, value)
    _forget_singletons()
    try:
        yield
    finally:
        await get_redis_client().aclose()
        _forget_singletons()


@pytest.fixture
def clock(process: None, monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """The clock of this process's config cache."""
    fake = FakeClock()
    monkeypatch.setattr(get_config_service(), "_clock", fake)
    return fake


@pytest.fixture
def other_process(
    process: None,
    mongo_client: AsyncIOMotorClient[dict[str, Any]],  # noqa: F811
) -> ConfigService:
    """The `ConfigService` of another process: it shares only the database."""
    settings = get_settings()
    return ConfigService(mongo_client[settings.mongo_db]["system_config"], settings)


@pytest.fixture
async def client(process: None) -> AsyncIterator[AsyncClient]:
    """The real API. Uploads are not queued, unless a test says so."""
    app.dependency_overrides[get_document_processing_enqueuer] = lambda: lambda _id: None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()
