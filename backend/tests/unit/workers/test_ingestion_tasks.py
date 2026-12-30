"""Unit tests for `process_document`, run eagerly without a broker.

`Task.apply()` goes through Celery's real tracer, so autoretry and
`on_failure` behave as they do in a worker (minus the backoff delays).
"""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.config import ConfigService
from app.core.settings import Settings
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.loaders import LoaderFactory
from app.domain.processing import (
    DocumentChunk,
    EmbeddingProviderError,
    IEmbeddingProvider,
    ITabularStore,
    Vector,
    VectorDimensionMismatchError,
    VectorStoreError,
)
from app.domain.storage.service import IStorageService
from app.workers import ingestion_tasks
from app.workers.celery_app import RETRY_KWARGS, TASK_MODULES, DeadLetterTask
from app.workers.ingestion_tasks import process_document
from tests.fakes import (
    FakeEmbeddingProvider,
    InMemoryDocumentRepository,
    InMemoryTabularStore,
    InMemoryVectorStore,
)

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
def tabular_store(repository: InMemoryDocumentRepository) -> AsyncMock:
    return AsyncMock(spec=ITabularStore, wraps=InMemoryTabularStore(repository))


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


@pytest.fixture
def queued_profilings(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    delay = MagicMock()
    monkeypatch.setattr(ingestion_tasks.profile_columns, "delay", delay)
    return delay


@pytest.fixture
def queued_indexings(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    delay = MagicMock()
    monkeypatch.setattr(ingestion_tasks.index_table_rows, "delay", delay)
    return delay


@pytest.fixture(autouse=True)
def _wiring(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    tabular_store: AsyncMock,
    storage: AsyncMock,
    embedding_provider: AsyncMock,
    vector_store: InMemoryVectorStore,
    dead_letters: MagicMock,
    queued_profilings: MagicMock,
    queued_indexings: MagicMock,
) -> None:
    _use_config(monkeypatch, None)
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
    queued_profilings: MagicMock,
    queued_indexings: MagicMock,
    filename: str,
) -> None:
    storage.read.return_value = (FIXTURES_DIR / filename).read_bytes()
    document = _create(repository, filename)

    _run(document)

    assert repository.status_history[document.id] == [UPLOADED, PROCESSING, READY]
    assert vector_store.chunks_of(document.id)
    queued_profilings.assert_not_called()
    queued_indexings.assert_not_called()


@pytest.mark.parametrize("filename", ["sample.csv", "sample.xlsx"])
def test_a_spreadsheet_becomes_ready_with_its_schema_and_no_vectors(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    vector_store: InMemoryVectorStore,
    queued_profilings: MagicMock,
    queued_indexings: MagicMock,
    filename: str,
) -> None:
    # Extracting a schema must not need a configured embedding provider.
    unconfigured = AsyncMock(side_effect=EmbeddingProviderError("OPENAI_API_KEY is not set"))
    monkeypatch.setattr(
        ingestion_tasks,
        "get_embedding_provider_factory",
        lambda: SimpleNamespace(get=unconfigured),
    )
    content = (FIXTURES_DIR / filename).read_bytes()
    storage.read.return_value = content
    document = _create(repository, filename)

    _run(document)

    assert repository.status_history[document.id] == [UPLOADED, PROCESSING, READY]
    loaded = LoaderFactory.get_loader(document.file_type).load(BytesIO(content), filename=filename)
    assert loaded.schema is not None
    assert loaded.schema["tables"]
    assert _reload(repository, document).schema_json == loaded.schema
    assert vector_store.stored == {}
    queued_profilings.assert_called_once_with(str(document.id))
    queued_indexings.assert_called_once_with(str(document.id), "org-1")


def test_a_spreadsheet_is_not_ready_until_its_profiling_is_queued(
    repository: InMemoryDocumentRepository, storage: AsyncMock, queued_profilings: MagicMock
) -> None:
    storage.read.return_value = b"a,b\n1,2\n"
    queued_profilings.side_effect = [ConnectionError("broker down"), None]
    document = _create(repository, "a.csv")

    _run(document)

    assert repository.status_history[document.id] == [UPLOADED, PROCESSING, PROCESSING, READY]
    assert queued_profilings.call_count == 2


def test_a_spreadsheet_is_not_ready_until_its_rows_are_stored(
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    tabular_store: AsyncMock,
    queued_profilings: MagicMock,
) -> None:
    storage.read.return_value = b"a,b\n1,2\n"
    working = InMemoryTabularStore(repository)
    failures = iter([ConnectionError("db down")])

    async def _store_rows(*args: Any) -> None:
        if (error := next(failures, None)) is not None:
            raise error
        await working.store_rows(*args)

    tabular_store.store_rows.side_effect = _store_rows
    document = _create(repository, "a.csv")

    _run(document)

    assert repository.status_history[document.id] == [UPLOADED, PROCESSING, PROCESSING, READY]
    rows = asyncio.run(working.query_rows(document.id, document.org_id, None))
    assert rows == [{"a": 1, "b": 2}]
    # The attempt that stored no rows queued no profiling.
    queued_profilings.assert_called_once()


def test_a_spreadsheet_deleted_while_processing_is_not_failed(
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    dead_letters: MagicMock,
    queued_profilings: MagicMock,
) -> None:
    document = _create(repository, "a.csv")

    async def _read(uri: str) -> bytes:
        await repository.update_status(document.id, DocumentStatus.DELETING)
        return b"a,b\n1,2\n"

    storage.read.side_effect = _read

    _run(document)

    stored = _reload(repository, document)
    assert (stored.status, stored.schema_json) == (DocumentStatus.DELETING, None)
    dead_letters.assert_not_called()
    queued_profilings.assert_not_called()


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


@pytest.fixture
def queued_deletions(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    delay = MagicMock()
    monkeypatch.setattr(ingestion_tasks.delete_document_vectors, "delay", delay)
    return delay


@pytest.mark.parametrize("fails_halfway", [False, True])
def test_a_document_deleted_while_processing_keeps_no_vectors(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    vector_store: InMemoryVectorStore,
    dead_letters: MagicMock,
    queued_deletions: MagicMock,
    fails_halfway: bool,
) -> None:
    upsert = vector_store.upsert

    async def _upsert(chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
        await repository.delete(chunks[0].document_id)
        await upsert(chunks, vectors)
        if fails_halfway:
            raise VectorStoreError("status=503")

    monkeypatch.setattr(vector_store, "upsert", _upsert)
    document = _create(repository)

    _run(document)

    assert storage.read.await_count == 1  # no pointless retry
    assert vector_store.stored == {}
    dead_letters.assert_not_called()
    queued_deletions.assert_not_called()


def test_vectors_of_a_deleted_document_are_removed_later_if_the_store_is_down(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    vector_store: InMemoryVectorStore,
    queued_deletions: MagicMock,
) -> None:
    document = _create(repository)
    upsert = vector_store.upsert

    with monkeypatch.context() as patch:

        async def _upsert(chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
            await repository.update_status(document.id, DocumentStatus.DELETING)
            await upsert(chunks, vectors)
            patch.setattr(vector_store, "delete", AsyncMock(side_effect=VectorStoreError("down")))

        patch.setattr(vector_store, "upsert", _upsert)
        _run(document)

    assert vector_store.chunks_of(document.id)
    queued_deletions.assert_called_once_with(str(document.id), "org-1")

    ingestion_tasks.delete_document_vectors.apply(args=queued_deletions.call_args.args)

    assert vector_store.stored == {}


def test_a_queued_vector_deletion_is_retried_then_dead_lettered(
    monkeypatch: pytest.MonkeyPatch, vector_store: InMemoryVectorStore, dead_letters: MagicMock
) -> None:
    delete = AsyncMock(side_effect=VectorStoreError("down"))
    monkeypatch.setattr(vector_store, "delete", delete)

    ingestion_tasks.delete_document_vectors.apply(args=[str(uuid4()), "org-1"])

    assert delete.await_count == 1 + RETRY_KWARGS["max_retries"]
    dead_letters.assert_called()


def test_a_document_being_deleted_is_skipped(
    repository: InMemoryDocumentRepository, storage: AsyncMock, vector_store: InMemoryVectorStore
) -> None:
    document = _create(repository)
    asyncio.run(repository.update_status(document.id, DocumentStatus.DELETING))

    _run(document)

    storage.read.assert_not_awaited()
    assert vector_store.stored == {}
    assert _reload(repository, document).status is DocumentStatus.DELETING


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


def _process_csv(repository: InMemoryDocumentRepository, storage: AsyncMock) -> Document:
    storage.read.return_value = b"id,note\n1,arrived late\n2,fine\n"
    document = _create(repository, "a.csv")
    _run(document)
    return document


def _index(document: Document) -> Any:
    return ingestion_tasks.index_table_rows.apply(args=[str(document.id), document.org_id])


def test_indexing_stores_a_vector_per_row_and_leaves_the_status_alone(
    repository: InMemoryDocumentRepository, storage: AsyncMock, vector_store: InMemoryVectorStore
) -> None:
    document = _process_csv(repository, storage)
    history = list(repository.status_history[document.id])

    for _ in range(2):  # a redelivered task changes nothing
        assert _index(document).successful()

    assert [chunk.content for chunk in vector_store.chunks_of(document.id)] == [
        "Table: a.csv\nid: 1\nnote: arrived late",
        "Table: a.csv\nid: 2\nnote: fine",
    ]
    assert repository.status_history[document.id] == history


def test_an_indexing_failure_is_retried_then_dead_lettered_and_the_document_stays_ready(
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    embedding_provider: AsyncMock,
    dead_letters: MagicMock,
) -> None:
    document = _process_csv(repository, storage)
    embedding_provider.embed_documents.side_effect = EmbeddingProviderError("status=429")

    _index(document)

    attempts = 1 + RETRY_KWARGS["max_retries"]
    assert embedding_provider.embed_documents.await_count == attempts
    dead_letters.assert_called()
    assert _reload(repository, document).status is READY


@pytest.mark.parametrize("fails_halfway", [False, True])
def test_a_spreadsheet_deleted_while_being_indexed_keeps_no_vectors(
    monkeypatch: pytest.MonkeyPatch,
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    vector_store: InMemoryVectorStore,
    dead_letters: MagicMock,
    fails_halfway: bool,
) -> None:
    document = _process_csv(repository, storage)
    upsert = vector_store.upsert
    upserts = 0

    async def _upsert(chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
        nonlocal upserts
        upserts += 1
        # The very last write, after which only the task itself can notice.
        if chunks[-1].index == 0:
            await repository.update_status(document.id, DocumentStatus.DELETING)
        await upsert(chunks, vectors)
        if fails_halfway and chunks[-1].index == 0:
            raise VectorStoreError("status=503")

    monkeypatch.setattr(vector_store, "upsert", _upsert)

    assert _index(document).successful()

    assert upserts == 2
    assert vector_store.stored == {}
    dead_letters.assert_not_called()


def test_indexing_a_deleted_spreadsheet_removes_what_an_interrupted_run_left(
    repository: InMemoryDocumentRepository,
    storage: AsyncMock,
    embedding_provider: AsyncMock,
    vector_store: InMemoryVectorStore,
) -> None:
    document = _process_csv(repository, storage)
    _index(document)
    assert vector_store.chunks_of(document.id)
    asyncio.run(repository.delete(document.id))
    embedding_provider.reset_mock()

    assert _index(document).successful()

    assert vector_store.stored == {}
    embedding_provider.embed_documents.assert_not_awaited()
