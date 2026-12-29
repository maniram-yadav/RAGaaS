"""Unit tests for `process_document`, run eagerly without a broker.

`Task.apply()` goes through Celery's real tracer, so autoretry and
`on_failure` behave as they do in a worker (minus the backoff delays).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.config import ConfigService
from app.core.settings import Settings
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.processing import (
    EmbeddingProviderError,
    IEmbeddingProvider,
    VectorDimensionMismatchError,
    VectorStoreError,
)
from app.domain.storage.service import IStorageService
from app.workers import ingestion_tasks
from app.workers.celery_app import RETRY_KWARGS, TASK_MODULES, DeadLetterTask
from app.workers.ingestion_tasks import process_document
from tests.fakes import FakeEmbeddingProvider, InMemoryDocumentRepository, InMemoryVectorStore

FIXTURES_DIR = Path(__file__).parents[1] / "domain" / "ingestion" / "loaders" / "fixtures"
UPLOADED, PROCESSING, READY, FAILED = (
    DocumentStatus.UPLOADED,
    DocumentStatus.PROCESSING,
    DocumentStatus.READY,
    DocumentStatus.FAILED,
)


@pytest.fixture
def repository() -> InMemoryDocumentRepository:
    return InMemoryDocumentRepository()


@pytest.fixture
def storage() -> AsyncMock:
    storage = AsyncMock(spec=IStorageService)
    storage.read.return_value = b"some text"
    return storage


@pytest.fixture
def embedding_provider() -> AsyncMock:
    return AsyncMock(spec=IEmbeddingProvider, wraps=FakeEmbeddingProvider())


@pytest.fixture
def vector_store() -> InMemoryVectorStore:
    return InMemoryVectorStore()


@pytest.fixture
def dead_letters(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    client = MagicMock()
    monkeypatch.setattr("app.workers.celery_app.redis.Redis.from_url", lambda url: client)
    return client.rpush


@pytest.fixture(autouse=True)
def _wiring(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    embedding_provider: AsyncMock,
    vector_store: InMemoryVectorStore,
    dead_letters: MagicMock,
) -> None:
    _use_config(monkeypatch, None)
    monkeypatch.setattr(
        ingestion_tasks,
        "get_repository_factory",
        lambda: SimpleNamespace(get_document_repository=AsyncMock(return_value=repository)),
    )
    monkeypatch.setattr(
        ingestion_tasks,
        "get_storage_factory",
        lambda: SimpleNamespace(get_storage_service=AsyncMock(return_value=storage)),
    )
    monkeypatch.setattr(
        ingestion_tasks,
        "get_embedding_provider_factory",
        lambda: SimpleNamespace(get=AsyncMock(return_value=embedding_provider)),
    )
    monkeypatch.setattr(
        ingestion_tasks,
        "get_vector_store_factory",
        lambda: SimpleNamespace(get=AsyncMock(return_value=vector_store)),
    )


def _use_config(monkeypatch: pytest.MonkeyPatch, ingestion: dict[str, object] | None) -> None:
    collection = AsyncMock()
    collection.find_one.return_value = {"ingestion": ingestion} if ingestion else None
    service = ConfigService(collection=collection, settings=Settings(_env_file=None))
    monkeypatch.setattr(ingestion_tasks, "get_config_service", lambda: service)


def _create(repository: InMemoryDocumentRepository, filename: str = "a.txt") -> Document:
    document = Document(
        org_id="org-1",
        filename=filename,
        file_type=Path(filename).suffix,
        storage_uri=f"fake://{filename}",
        uploaded_by=uuid4(),
    )
    return asyncio.run(repository.create(document))


def _reload(repository: InMemoryDocumentRepository, document: Document) -> Document:
    stored = asyncio.run(repository.get_by_id(document.id))
    assert stored is not None
    return stored


def _run(document: Document) -> None:
    process_document.apply(args=[str(document.id)])


def test_task_follows_the_worker_conventions() -> None:
    assert process_document.name == "ingestion.process_document"
    assert isinstance(process_document, DeadLetterTask)
    assert process_document.max_retries == RETRY_KWARGS["max_retries"]
    assert process_document.ignore_result is True
    assert ingestion_tasks.__name__ in TASK_MODULES


@pytest.mark.parametrize("filename", ["sample.txt", "sample.pdf", "sample.docx"])
def test_document_goes_from_uploaded_through_processing_to_ready(
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    vector_store: InMemoryVectorStore,
    filename: str,
) -> None:
    storage.read.return_value = (FIXTURES_DIR / filename).read_bytes()
    document = _create(repository, filename)

    _run(document)

    assert repository.status_history[document.id] == [UPLOADED, PROCESSING, READY]
    assert vector_store.chunks_of(document.id)


def test_a_transient_failure_is_retried_until_ready(
    repository: InMemoryDocumentRepository, storage: AsyncMock, dead_letters: MagicMock
) -> None:
    storage.read.side_effect = [ConnectionError("blip"), b"some text"]
    document = _create(repository)

    _run(document)

    assert repository.status_history[document.id] == [UPLOADED, PROCESSING, PROCESSING, READY]
    dead_letters.assert_not_called()


def test_a_persistent_failure_ends_failed_and_dead_lettered(
    repository: InMemoryDocumentRepository, storage: AsyncMock, dead_letters: MagicMock
) -> None:
    storage.read.side_effect = ConnectionError("down")
    document = _create(repository)

    _run(document)

    assert storage.read.await_count == 1 + RETRY_KWARGS["max_retries"]
    assert repository.status_history[document.id][-1] is FAILED
    dead_letters.assert_called()


@pytest.mark.parametrize("step", ["embed", "store"])
def test_a_persistent_provider_failure_ends_failed_with_its_reason(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    embedding_provider: AsyncMock,
    vector_store: InMemoryVectorStore,
    step: str,
) -> None:
    upsert = AsyncMock(side_effect=VectorStoreError("store failed: status=503"))
    if step == "store":
        monkeypatch.setattr(vector_store, "upsert", upsert)
        failing, reason = upsert, "store failed: status=503"
    else:
        failing, reason = embedding_provider.embed_documents, "embed failed: status=429"
        failing.side_effect = EmbeddingProviderError(reason)
    document = _create(repository)

    _run(document)

    assert failing.await_count == 1 + RETRY_KWARGS["max_retries"]
    stored = _reload(repository, document)
    assert (stored.status, stored.error_reason) == (FAILED, reason)
    assert vector_store.stored == {}


def test_a_missing_provider_configuration_ends_failed_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, repository: InMemoryDocumentRepository
) -> None:
    error = EmbeddingProviderError("OPENAI_API_KEY is not set")
    monkeypatch.setattr(
        ingestion_tasks,
        "get_embedding_provider_factory",
        lambda: SimpleNamespace(get=AsyncMock(side_effect=error)),
    )
    document = _create(repository)

    _run(document)

    stored = _reload(repository, document)
    assert (stored.status, stored.error_reason) == (FAILED, "OPENAI_API_KEY is not set")


def test_a_dimension_mismatch_fails_without_retrying(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    vector_store: InMemoryVectorStore,
) -> None:
    upsert = AsyncMock(side_effect=VectorDimensionMismatchError(expected=1536, actual=32))
    monkeypatch.setattr(vector_store, "upsert", upsert)
    document = _create(repository)

    _run(document)

    upsert.assert_awaited_once()
    stored = _reload(repository, document)
    assert stored.status is FAILED
    assert "re-embedded" in (stored.error_reason or "")


def test_an_unexpected_error_is_stored_without_its_message(
    repository: InMemoryDocumentRepository, storage: AsyncMock
) -> None:
    storage.read.side_effect = ConnectionError("postgresql://raas:hunter2@db")
    document = _create(repository)

    _run(document)

    reason = _reload(repository, document).error_reason
    assert reason == "Unexpected error during processing (ConnectionError)"


def test_reprocessing_successfully_clears_the_earlier_reason(
    repository: InMemoryDocumentRepository, storage: AsyncMock
) -> None:
    document = _create(repository)
    storage.read.side_effect = ConnectionError("down")
    _run(document)
    storage.read.side_effect = None

    _run(document)

    stored = _reload(repository, document)
    assert (stored.status, stored.error_reason) == (READY, None)


def test_an_unsupported_type_fails_without_retrying(
    repository: InMemoryDocumentRepository, dead_letters: MagicMock
) -> None:
    document = _create(repository, "sheet.xyz")

    _run(document)

    assert repository.status_history[document.id] == [UPLOADED, PROCESSING, FAILED]
    dead_letters.assert_called_once()


def test_a_document_deleted_while_queued_is_skipped(dead_letters: MagicMock) -> None:
    result = process_document.apply(args=[str(uuid4())])

    assert result.successful()
    dead_letters.assert_not_called()


@pytest.mark.parametrize(
    ("ingestion", "expected"),
    [
        (None, (1000, 200)),
        # A section stored before `chunking` existed must not break processing.
        ({"max_upload_size_bytes": 5}, (1000, 200)),
        ({"chunking": {"chunk_size": 300}}, (300, 200)),
        ({"chunking": {"by_file_type": {"pdf": {"chunk_size": 400}}}}, (400, 200)),
    ],
)
async def test_pipeline_uses_the_configured_chunking(
    monkeypatch: pytest.MonkeyPatch,
    ingestion: dict[str, object] | None,
    expected: tuple[int, int],
) -> None:
    _use_config(monkeypatch, ingestion)

    pipeline = await ingestion_tasks._build_pipeline()  # noqa: SLF001 - wiring under test

    config = pipeline._chunking.for_file_type(".pdf")  # noqa: SLF001
    assert (config.chunk_size, config.chunk_overlap) == expected
