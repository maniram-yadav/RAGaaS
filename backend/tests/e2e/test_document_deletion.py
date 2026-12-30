"""`DELETE /api/documents/{id}` over in-memory fakes: order, partial failures, workers.

The flow over real infrastructure is in `tests/integration/chat/test_chat_flow.py`.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_current_user
from app.api.documents import get_document_repository, get_storage_service
from app.core.config import ConfigService
from app.core.settings import Settings
from app.core.vector_store_factory import get_vector_store_factory
from app.domain.ingestion.entities import Document
from app.domain.processing import DocumentChunk, VectorStoreError
from app.domain.users.entities import User
from app.infrastructure.storage.local import LocalFsStorage
from app.main import app
from app.workers import ingestion_tasks
from tests.fakes import FakeEmbeddingProvider, InMemoryDocumentRepository, InMemoryVectorStore

ORG = "org-1"


def _user(org_id: str) -> User:
    return User(email="a@example.com", hashed_password="x", name="A", org_id=org_id, id=uuid4())


@pytest.fixture
def repository() -> InMemoryDocumentRepository:
    return InMemoryDocumentRepository()


@pytest.fixture
def storage(tmp_path: Path) -> LocalFsStorage:
    return LocalFsStorage(tmp_path)


@pytest.fixture
def vector_store() -> InMemoryVectorStore:
    return InMemoryVectorStore()


def _factory(product: object, method: str = "get") -> Callable[[], Any]:
    return lambda: SimpleNamespace(**{method: AsyncMock(return_value=product)})


@pytest.fixture
async def client(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    storage: LocalFsStorage,
    vector_store: InMemoryVectorStore,
) -> AsyncIterator[AsyncClient]:
    """The API and the worker's task body, sharing the same fakes."""
    config = ConfigService(collection=None, settings=Settings(_env_file=None))
    for name, factory in {
        "get_config_service": lambda: config,
        "get_repository_factory": _factory(repository, "get_document_repository"),
        "get_storage_factory": _factory(storage, "get_storage_service"),
        "get_embedding_provider_factory": _factory(FakeEmbeddingProvider()),
        "get_vector_store_factory": _factory(vector_store),
    }.items():
        monkeypatch.setattr(ingestion_tasks, name, factory)
    app.dependency_overrides.update(
        {
            get_current_user: lambda: _user(ORG),
            get_document_repository: lambda: repository,
            get_storage_service: lambda: storage,
            get_vector_store_factory: _factory(vector_store),
        }
    )
    # Unhandled errors become a 500, as they do for a real client.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()


async def _create(
    repository: InMemoryDocumentRepository, storage: LocalFsStorage, *, processed: bool = True
) -> Document:
    document = await repository.create(
        Document(
            org_id=ORG,
            filename="a.txt",
            file_type=".txt",
            storage_uri=await storage.save("a.txt", b"some text"),
            uploaded_by=uuid4(),
        )
    )
    if processed:
        await ingestion_tasks._process(document.id)
    return document


async def _status(client: AsyncClient, document_id: UUID) -> str | None:
    response = await client.get(f"/api/documents/{document_id}")
    return None if response.status_code == 404 else str(response.json()["status"])


async def _delete(client: AsyncClient, document_id: UUID) -> int:
    return (await client.delete(f"/api/documents/{document_id}")).status_code


async def test_delete_removes_vectors_file_and_row_but_nothing_else(
    client: AsyncClient,
    repository: InMemoryDocumentRepository,
    storage: LocalFsStorage,
    vector_store: InMemoryVectorStore,
    tmp_path: Path,
) -> None:
    document = await _create(repository, storage)
    kept = await _create(repository, storage)
    assert vector_store.chunks_of(document.id)

    assert await _delete(client, document.id) == 204

    assert vector_store.chunks_of(document.id) == []
    assert await _status(client, document.id) is None
    assert len(list(tmp_path.iterdir())) == 1
    assert vector_store.chunks_of(kept.id)
    assert await _status(client, kept.id) == "ready"
    assert await _delete(client, document.id) == 404


async def test_an_unavailable_vector_store_is_a_503_and_the_delete_can_be_retried(
    monkeypatch: pytest.MonkeyPatch,
    client: AsyncClient,
    repository: InMemoryDocumentRepository,
    storage: LocalFsStorage,
    vector_store: InMemoryVectorStore,
) -> None:
    document = await _create(repository, storage)
    with monkeypatch.context() as patch:
        patch.setattr(vector_store, "delete", AsyncMock(side_effect=VectorStoreError("down")))

        response = await client.delete(f"/api/documents/{document.id}")

    assert response.status_code == 503
    assert response.json() == {"detail": "The document could not be deleted. Please try again."}
    # Still listed, so its remaining vectors belong to a document the user can see.
    assert await _status(client, document.id) == "deleting"
    assert await storage.read(document.storage_uri) == b"some text"

    assert await _delete(client, document.id) == 204
    assert (vector_store.stored, await _status(client, document.id)) == ({}, None)


@pytest.mark.parametrize("failing", ["storage", "repository"])
async def test_a_later_failure_keeps_the_document_listed_without_vectors(
    monkeypatch: pytest.MonkeyPatch,
    client: AsyncClient,
    repository: InMemoryDocumentRepository,
    storage: LocalFsStorage,
    vector_store: InMemoryVectorStore,
    failing: str,
) -> None:
    document = await _create(repository, storage)
    target = {"storage": storage, "repository": repository}[failing]
    with monkeypatch.context() as patch:
        patch.setattr(target, "delete", AsyncMock(side_effect=OSError("broken")))

        assert await _delete(client, document.id) == 500

    assert vector_store.stored == {}
    assert await _status(client, document.id) == "deleting"
    assert await _delete(client, document.id) == 204
    assert await _status(client, document.id) is None


async def test_another_orgs_document_is_a_404_and_left_alone(
    client: AsyncClient,
    repository: InMemoryDocumentRepository,
    storage: LocalFsStorage,
    vector_store: InMemoryVectorStore,
) -> None:
    document = await _create(repository, storage)
    app.dependency_overrides[get_current_user] = lambda: _user("org-2")

    assert await _delete(client, document.id) == 404

    app.dependency_overrides[get_current_user] = lambda: _user(ORG)
    assert await _status(client, document.id) == "ready"
    assert vector_store.chunks_of(document.id)
    assert await storage.read(document.storage_uri) == b"some text"


async def test_a_document_deleted_before_the_worker_stores_it_keeps_no_vectors(
    monkeypatch: pytest.MonkeyPatch,
    client: AsyncClient,
    repository: InMemoryDocumentRepository,
    storage: LocalFsStorage,
    vector_store: InMemoryVectorStore,
) -> None:
    document = await _create(repository, storage, processed=False)
    upsert = vector_store.upsert
    stored: list[int] = []

    async def _upsert(chunks: list[DocumentChunk], vectors: list[list[float]]) -> None:
        assert await _delete(client, document.id) == 204
        await upsert(chunks, vectors)
        stored.append(len(vector_store.stored))

    monkeypatch.setattr(vector_store, "upsert", _upsert)

    await ingestion_tasks._process(document.id)

    assert stored == [1]
    assert vector_store.stored == {}


@pytest.mark.parametrize("already_running", [True, False])
async def test_a_worker_finishing_between_the_delete_steps_leaves_no_vectors(
    monkeypatch: pytest.MonkeyPatch,
    client: AsyncClient,
    repository: InMemoryDocumentRepository,
    storage: LocalFsStorage,
    vector_store: InMemoryVectorStore,
    already_running: bool,
) -> None:
    """The vectors are gone but the row still exists, so looking for a missing row would leak."""
    document = await _create(repository, storage, processed=False)
    vectors_deleted, worker_done = asyncio.Event(), asyncio.Event()
    delete_file, read_file = storage.delete, storage.read
    requests: list[asyncio.Task[int]] = []

    async def _wait_for_the_worker(uri: str) -> None:
        vectors_deleted.set()
        await worker_done.wait()
        await delete_file(uri)

    async def _request_delete() -> None:
        requests.append(asyncio.create_task(_delete(client, document.id)))
        await vectors_deleted.wait()

    async def _read_then_request_delete(uri: str) -> bytes:
        content = await read_file(uri)
        await _request_delete()
        return content

    monkeypatch.setattr(storage, "delete", _wait_for_the_worker)
    if already_running:
        monkeypatch.setattr(storage, "read", _read_then_request_delete)
    else:
        await _request_delete()

    async with asyncio.timeout(10):
        await ingestion_tasks._process(document.id)
        assert await _status(client, document.id) == "deleting"
        worker_done.set()
        assert await requests[0] == 204

    assert vector_store.stored == {}
    assert await _status(client, document.id) is None
