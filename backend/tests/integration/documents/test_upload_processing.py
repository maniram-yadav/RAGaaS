"""Integration test for upload -> background processing (STORY-015) over the
real infrastructure: Redis as the Celery broker, Postgres for the metadata,
local disk for the bytes, and an embedded worker running `process_document`.

The API side uses an engine bound to the test's event loop, while the worker
resolves its own through the real `RepositoryFactory` singleton path on the
`async_bridge` loop. Several documents are processed in a row on purpose: a
connection pool bound to a finished loop would only fail from the second on.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from celery import Celery
from celery.contrib.testing.worker import start_worker
from httpx import ASGITransport, AsyncClient
from kombu.asynchronous import set_event_loop
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.deps import get_current_user
from app.api.documents import get_document_repository, get_storage_service
from app.core.config import ConfigService, get_config_service
from app.core.repository_factory import RepositoryFactory
from app.core.settings import get_settings
from app.core.storage_factory import StorageFactory
from app.domain.users.entities import User
from app.infrastructure.db.postgres.document_repository import PostgresDocumentRepository
from app.infrastructure.db.postgres.session import create_postgres_engine, get_postgres_sessionmaker
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from app.infrastructure.storage.local import LocalFsStorage
from app.main import app
from app.workers import celery_app as celery_app_module
from app.workers import ingestion_tasks
from app.workers.async_bridge import run_async

FIXTURES_DIR = (
    Path(__file__).parents[2] / "unit" / "domain" / "ingestion" / "loaders" / "fixtures"
)


@pytest.fixture
def config_service(_infra_env: None, tmp_path: Path) -> ConfigService:
    settings = get_settings().model_copy(update={"local_storage_base_path": str(tmp_path)})
    return ConfigService(collection=None, settings=settings)


async def _dispose_worker_engine() -> None:
    if get_postgres_sessionmaker.cache_info().currsize:
        await get_postgres_sessionmaker().kw["bind"].dispose()
    get_postgres_sessionmaker.cache_clear()


@pytest.fixture
def worker_app(config_service: ConfigService) -> Iterator[Celery]:
    """The production Celery modules, rebuilt against the containers."""
    importlib.reload(celery_app_module)
    importlib.reload(ingestion_tasks)
    get_postgres_sessionmaker.cache_clear()
    set_event_loop(None)
    with pytest.MonkeyPatch.context() as patch:
        # Only `system_config` resolution is swapped: there is no Mongo here.
        patch.setattr(ingestion_tasks, "get_config_service", lambda: config_service)
        patch.setattr(
            ingestion_tasks, "get_repository_factory", lambda: RepositoryFactory(config_service)
        )
        patch.setattr(
            ingestion_tasks, "get_storage_factory", lambda: StorageFactory(config_service)
        )
        yield celery_app_module.celery_app
    set_event_loop(None)
    run_async(_dispose_worker_engine())
    importlib.reload(celery_app_module)
    importlib.reload(ingestion_tasks)


@pytest.fixture
async def client(
    config_service: ConfigService, user_repository: PostgresUserRepository, tmp_path: Path
) -> AsyncIterator[AsyncClient]:
    user = await user_repository.create(
        User(email="processing@example.com", hashed_password="x", name="Uploader")
    )
    engine = create_postgres_engine()
    repository = PostgresDocumentRepository(async_sessionmaker(engine, expire_on_commit=False))
    app.dependency_overrides.update(
        {
            get_current_user: lambda: user,
            get_config_service: lambda: config_service,
            get_document_repository: lambda: repository,
            get_storage_service: lambda: LocalFsStorage(tmp_path),
        }
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as async_client:
            yield async_client
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_uploaded_documents_become_ready(worker_app: Celery, client: AsyncClient) -> None:
    with start_worker(worker_app, perform_ping_check=False):
        for filename in ("sample.txt", "sample.pdf", "sample.docx"):
            response = await client.post(
                "/api/documents/upload",
                files={"file": (filename, (FIXTURES_DIR / filename).read_bytes())},
            )
            assert response.status_code == 201, response.text
            assert response.json()["status"] == "uploaded"

            async with asyncio.timeout(20):
                status = "uploaded"
                while status in ("uploaded", "processing"):
                    await asyncio.sleep(0.05)
                    document = await client.get(f"/api/documents/{response.json()['id']}")
                    status = document.json()["status"]
            assert status == "ready"
