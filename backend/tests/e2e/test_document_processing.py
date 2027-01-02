"""End-to-end upload -> background processing flow.

Real FastAPI endpoint, real `LocalFsStorage`, and a real embedded Celery
worker, joined by Kombu's in-memory broker so no external service is needed.
The same flow over real Redis and Postgres lives in
`tests/integration/documents/test_upload_processing.py`.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from celery import Celery
from celery.contrib.testing.worker import start_worker
from httpx import ASGITransport, AsyncClient
from kombu.asynchronous import set_event_loop

from app.api.deps import get_current_user
from app.api.documents import (
    get_document_processing_enqueuer,
    get_document_repository,
    get_storage_service,
)
from app.api.quotas import get_quota_service
from app.core.config import ConfigService, get_config_service
from app.core.settings import Settings, get_settings
from app.domain.ingestion.entities import DocumentStatus
from app.domain.users.entities import User
from app.infrastructure.storage.local import LocalFsStorage
from app.main import app
from app.workers import celery_app as celery_app_module
from app.workers import ingestion_tasks, tabular_tasks
from tests.fakes import (
    ColumnDescribingLLM,
    FakeEmbeddingProvider,
    InMemoryDocumentRepository,
    InMemoryTabularProfileRepository,
    InMemoryTabularStore,
    InMemoryVectorStore,
    no_quotas,
)

FIXTURES_DIR = (
    Path(__file__).parents[1] / "unit" / "domain" / "ingestion" / "loaders" / "fixtures"
)


@pytest.fixture
def repository() -> InMemoryDocumentRepository:
    return InMemoryDocumentRepository()


@pytest.fixture
def in_memory_celery(monkeypatch: pytest.MonkeyPatch) -> Iterator[Celery]:
    """Rebuild the production Celery wiring on top of the in-memory broker."""
    monkeypatch.setenv("REDIS_URL", "memory://")
    get_settings.cache_clear()
    importlib.reload(celery_app_module)
    celery_app_module.celery_app.conf.result_backend = "cache+memory://"
    importlib.reload(tabular_tasks)
    importlib.reload(ingestion_tasks)
    set_event_loop(None)
    try:
        yield celery_app_module.celery_app
    finally:
        set_event_loop(None)
        monkeypatch.undo()
        get_settings.cache_clear()
        importlib.reload(celery_app_module)
        importlib.reload(tabular_tasks)
        importlib.reload(ingestion_tasks)


@pytest.fixture
async def client(
    repository: InMemoryDocumentRepository, tmp_path: Path
) -> AsyncIterator[AsyncClient]:
    config_service = ConfigService(collection=None, settings=Settings(_env_file=None))
    user = User(email="e2e@example.com", hashed_password="x", name="E2E", id=uuid4())
    app.dependency_overrides.update(
        {
            get_current_user: lambda: user,
            get_config_service: lambda: config_service,
            get_document_repository: lambda: repository,
            get_storage_service: lambda: LocalFsStorage(tmp_path),
            get_quota_service: no_quotas,
        }
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as async_client:
            yield async_client
    finally:
        app.dependency_overrides.clear()


async def _upload(client: AsyncClient, filename: str, content: bytes) -> dict[str, str]:
    response = await client.post("/api/documents/upload", files={"file": (filename, content)})
    assert response.status_code == 201, response.text
    body: dict[str, str] = response.json()
    return body


async def _wait_until_done(client: AsyncClient, document_id: str) -> str:
    async with asyncio.timeout(20):
        while True:
            response = await client.get(f"/api/documents/{document_id}")
            status = str(response.json()["status"])
            if status in ("ready", "failed"):
                return status
            await asyncio.sleep(0.05)


async def test_uploads_are_processed_to_ready_by_a_worker(
    monkeypatch: pytest.MonkeyPatch,
    in_memory_celery: Celery,
    client: AsyncClient,
    repository: InMemoryDocumentRepository,
    tmp_path: Path,
) -> None:
    """AC1 for every text type, through the real `.delay()` and a real worker."""
    monkeypatch.setattr(
        ingestion_tasks,
        "get_config_service",
        lambda: ConfigService(collection=None, settings=Settings(_env_file=None)),
    )
    tabular_store = InMemoryTabularStore(repository)
    monkeypatch.setattr(
        ingestion_tasks,
        "get_repository_factory",
        lambda: SimpleNamespace(
            get_document_repository=AsyncMock(return_value=repository),
            get_tabular_store=AsyncMock(return_value=tabular_store),
        ),
    )
    monkeypatch.setattr(
        ingestion_tasks,
        "get_storage_factory",
        lambda: SimpleNamespace(
            get_storage_service=AsyncMock(return_value=LocalFsStorage(tmp_path))
        ),
    )
    vector_store = InMemoryVectorStore()
    monkeypatch.setattr(
        ingestion_tasks,
        "get_embedding_provider_factory",
        lambda: SimpleNamespace(get=AsyncMock(return_value=FakeEmbeddingProvider())),
    )
    monkeypatch.setattr(
        ingestion_tasks,
        "get_vector_store_factory",
        lambda: SimpleNamespace(get=AsyncMock(return_value=vector_store)),
    )

    profiles = InMemoryTabularProfileRepository(repository)
    monkeypatch.setattr(
        tabular_tasks,
        "get_repository_factory",
        lambda: SimpleNamespace(
            get_document_repository=AsyncMock(return_value=repository),
            get_tabular_profile_repository=AsyncMock(return_value=profiles),
        ),
    )
    monkeypatch.setattr(
        tabular_tasks,
        "get_llm_provider_factory",
        lambda: SimpleNamespace(get=AsyncMock(return_value=ColumnDescribingLLM())),
    )

    with start_worker(in_memory_celery, perform_ping_check=False):
        for filename in ("sample.txt", "sample.pdf", "sample.docx"):
            body = await _upload(client, filename, (FIXTURES_DIR / filename).read_bytes())
            assert body["status"] == "uploaded"

            assert await _wait_until_done(client, body["id"]) == "ready"
            assert repository.status_history[UUID(body["id"])] == [
                DocumentStatus.UPLOADED,
                DocumentStatus.PROCESSING,
                DocumentStatus.READY,
            ]
            assert vector_store.chunks_of(UUID(body["id"]))

        # Spreadsheets get a schema, visible through the API, and stored rows.
        for filename in ("sample.csv", "sample.xlsx"):
            body = await _upload(client, filename, (FIXTURES_DIR / filename).read_bytes())
            assert body["schema_json"] is None

            assert await _wait_until_done(client, body["id"]) == "ready"
            processed = (await client.get(f"/api/documents/{body['id']}")).json()
            (table, *_) = processed["schema_json"]["tables"]
            assert table["columns"][0]["name"] == "product"

            document = await repository.get_by_id(UUID(body["id"]))
            assert document is not None
            for described in processed["schema_json"]["tables"]:
                rows = await tabular_store.query_rows(
                    document.id, document.org_id, described["name"]
                )
                assert len(rows) == described["row_count"] > 0

            # So is indexing: every row becomes searchable (STORY-032).
            row_count = sum(t["row_count"] for t in processed["schema_json"]["tables"])
            async with asyncio.timeout(20):
                while True:
                    chunks = vector_store.chunks_of(document.id)
                    if len(chunks) >= row_count:
                        break
                    await asyncio.sleep(0.05)
            assert all(chunk.row for chunk in chunks)

            # Profiling is a second task, so it may finish after `ready`.
            async with asyncio.timeout(20):
                while True:
                    stored = await profiles.get_by_document(document.id, document.org_id)
                    if stored:
                        break
                    await asyncio.sleep(0.05)
            assert [(p.table_name, p.column_name) for p in stored] == [
                (table["name"], column["name"])
                for table in processed["schema_json"]["tables"]
                for column in table["columns"]
            ]


async def test_upload_queues_the_document_exactly_once(client: AsyncClient) -> None:
    queued: list[str] = []
    app.dependency_overrides[get_document_processing_enqueuer] = lambda: queued.append

    body = await _upload(client, "a.txt", b"hello")

    assert queued == [body["id"]]


async def test_a_rejected_upload_queues_nothing(client: AsyncClient) -> None:
    queued: list[str] = []
    app.dependency_overrides[get_document_processing_enqueuer] = lambda: queued.append

    response = await client.post("/api/documents/upload", files={"file": ("a.exe", b"MZ")})

    assert response.status_code == 415
    assert queued == []


async def test_an_unreachable_broker_marks_the_document_failed(
    client: AsyncClient, repository: InMemoryDocumentRepository
) -> None:
    def _unreachable(document_id: str) -> None:
        raise ConnectionError("broker down")

    app.dependency_overrides[get_document_processing_enqueuer] = lambda: _unreachable

    body = await _upload(client, "a.txt", b"hello")

    assert body["status"] == "failed"
    response = await client.get(f"/api/documents/{body['id']}")
    assert response.json()["status"] == "failed"
    stored = await repository.get_by_id(UUID(body["id"]))
    assert stored is not None
    assert stored.error_reason == "The document could not be queued for processing"
