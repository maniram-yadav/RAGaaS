"""Integration test for upload -> background processing over the real
infrastructure: Redis as the Celery broker, Postgres for the metadata, Qdrant
for the vectors, local disk for the bytes, and an embedded worker running
`process_document`. Only the embedding provider and the LLM are fakes (no live API calls).

The API side uses an engine bound to the test's event loop, while the worker
resolves its own through the real `RepositoryFactory` singleton path on the
`async_bridge` loop. Several documents are processed in a row on purpose: a
connection pool bound to a finished loop would only fail from the second on.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import AsyncIterator, Iterator
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4, uuid5

import pytest
from celery import Celery
from celery.contrib.testing.worker import start_worker
from httpx import ASGITransport, AsyncClient
from kombu.asynchronous import set_event_loop
from openpyxl import Workbook
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy.ext.asyncio import async_sessionmaker
from testcontainers.qdrant import QdrantContainer

from app.api.deps import get_current_user
from app.api.documents import get_document_repository, get_storage_service
from app.api.quotas import get_quota_service
from app.core.config import ConfigService, get_config_service
from app.core.repository_factory import RepositoryFactory
from app.core.settings import get_settings
from app.core.storage_factory import StorageFactory
from app.core.vector_store_factory import VectorStoreFactory
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.loaders import LoaderFactory
from app.domain.processing import (
    AggregateFunction,
    Aggregation,
    AnswerMode,
    ChunkFilter,
    ColumnSelection,
    EmbeddingProviderError,
    FilterOperator,
    IEmbeddingProvider,
    RowFilter,
    SerializedRowRetriever,
    TabularColumnProfile,
)
from app.domain.users.entities import User
from app.infrastructure.db.postgres.document_repository import PostgresDocumentRepository
from app.infrastructure.db.postgres.session import create_postgres_engine, get_postgres_sessionmaker
from app.infrastructure.db.postgres.tabular_profile_repository import (
    PostgresTabularProfileRepository,
)
from app.infrastructure.db.postgres.tabular_store import PostgresTabularStore
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from app.infrastructure.storage.local import LocalFsStorage
from app.infrastructure.vectorstore.qdrant import (
    COLLECTION_NAME,
    QdrantVectorStore,
    get_qdrant_client,
)
from app.main import app
from app.workers import celery_app as celery_app_module
from app.workers import ingestion_tasks, tabular_tasks
from app.workers.async_bridge import run_async
from tests.fakes import ColumnDescribingLLM, FakeEmbeddingProvider, no_quotas

FIXTURES_DIR = (
    Path(__file__).parents[2] / "unit" / "domain" / "ingestion" / "loaders" / "fixtures"
)


@pytest.fixture(scope="module")
def _qdrant_env(_infra_env: None) -> Iterator[None]:
    """Point bootstrap `Settings` at a real Qdrant, as `_infra_env` does for the rest."""
    with (
        QdrantContainer("qdrant/qdrant:v1.11.0") as container,
        pytest.MonkeyPatch.context() as patch,
    ):
        patch.setenv("QDRANT_URL", f"http://{container.rest_host_address}")
        patch.setenv("QDRANT_API_KEY", "")
        # Keep the real retry count, but don't wait minutes between attempts.
        patch.setenv("WORKER_TASK_RETRY_BACKOFF_MAX_SECONDS", "0")
        get_settings.cache_clear()
        yield
    get_settings.cache_clear()


@pytest.fixture
async def qdrant(_qdrant_env: None) -> AsyncIterator[AsyncQdrantClient]:
    """A client for the test itself; the worker's own is bound to the worker's loop."""
    client = AsyncQdrantClient(url=get_settings().qdrant_url)
    try:
        yield client
    finally:
        await client.close()


@pytest.fixture
def embedding_provider() -> AsyncMock:
    return AsyncMock(spec=IEmbeddingProvider, wraps=FakeEmbeddingProvider())


@pytest.fixture
def config_service(_qdrant_env: None, tmp_path: Path) -> ConfigService:
    settings = get_settings().model_copy(update={"local_storage_base_path": str(tmp_path)})
    return ConfigService(collection=None, settings=settings)


async def _dispose_worker_clients() -> None:
    if get_qdrant_client.cache_info().currsize:
        await get_qdrant_client().close()
    get_qdrant_client.cache_clear()
    if get_postgres_sessionmaker.cache_info().currsize:
        await get_postgres_sessionmaker().kw["bind"].dispose()
    get_postgres_sessionmaker.cache_clear()


@pytest.fixture
def worker_app(
    config_service: ConfigService, embedding_provider: AsyncMock
) -> Iterator[Celery]:
    """The production Celery modules, rebuilt against the containers."""
    importlib.reload(celery_app_module)
    importlib.reload(tabular_tasks)
    importlib.reload(ingestion_tasks)
    get_postgres_sessionmaker.cache_clear()
    get_qdrant_client.cache_clear()
    set_event_loop(None)
    with pytest.MonkeyPatch.context() as patch:
        # Besides the embedding provider and the LLM, only `system_config` resolution is
        # swapped: there is no Mongo here.
        patch.setattr(ingestion_tasks, "get_config_service", lambda: config_service)
        patch.setattr(
            ingestion_tasks, "get_repository_factory", lambda: RepositoryFactory(config_service)
        )
        patch.setattr(
            ingestion_tasks, "get_storage_factory", lambda: StorageFactory(config_service)
        )
        patch.setattr(
            ingestion_tasks, "get_vector_store_factory", lambda: VectorStoreFactory(config_service)
        )
        patch.setattr(
            ingestion_tasks,
            "get_embedding_provider_factory",
            lambda: SimpleNamespace(get=AsyncMock(return_value=embedding_provider)),
        )
        patch.setattr(
            tabular_tasks, "get_repository_factory", lambda: RepositoryFactory(config_service)
        )
        patch.setattr(
            tabular_tasks,
            "get_llm_provider_factory",
            lambda: SimpleNamespace(get=AsyncMock(return_value=ColumnDescribingLLM())),
        )
        # A worker stopped right after the status changed hasn't acked its task
        # yet (`task_acks_late`), so the broker would redeliver it to this one.
        celery_app_module.celery_app.control.purge()
        yield celery_app_module.celery_app
    set_event_loop(None)
    run_async(_dispose_worker_clients())
    importlib.reload(celery_app_module)
    importlib.reload(tabular_tasks)
    importlib.reload(ingestion_tasks)


@pytest.fixture
async def repository(_infra_env: None) -> AsyncIterator[PostgresDocumentRepository]:
    engine = create_postgres_engine()
    try:
        yield PostgresDocumentRepository(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


@pytest.fixture
async def profile_repository(
    _infra_env: None,
) -> AsyncIterator[PostgresTabularProfileRepository]:
    engine = create_postgres_engine()
    try:
        yield PostgresTabularProfileRepository(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


@pytest.fixture
async def tabular_store(_infra_env: None) -> AsyncIterator[PostgresTabularStore]:
    engine = create_postgres_engine()
    try:
        yield PostgresTabularStore(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


@pytest.fixture
async def client(
    config_service: ConfigService,
    user_repository: PostgresUserRepository,
    repository: PostgresDocumentRepository,
    tmp_path: Path,
) -> AsyncIterator[AsyncClient]:
    user = await user_repository.create(
        User(email=f"processing-{uuid4()}@example.com", hashed_password="x", name="Uploader")
    )
    app.dependency_overrides.update(
        {
            get_current_user: lambda: user,
            get_config_service: lambda: config_service,
            get_document_repository: lambda: repository,
            get_storage_service: lambda: LocalFsStorage(tmp_path),
            # The real one would share the worker's database connections, which belong to
            # another event loop. Quotas are tested in `tests/integration/billing`.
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


async def _upload_and_wait(
    client: AsyncClient, repository: PostgresDocumentRepository, filename: str, content: bytes
) -> Document:
    """Upload through the API and return the document once the worker is done with it."""
    response = await client.post("/api/documents/upload", files={"file": (filename, content)})
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "uploaded"
    async with asyncio.timeout(30):
        status = "uploaded"
        while status in ("uploaded", "processing"):
            await asyncio.sleep(0.05)
            status = (await client.get(f"/api/documents/{response.json()['id']}")).json()["status"]
    document = await repository.get_by_id(UUID(response.json()["id"]))
    assert document is not None
    assert document.status == status
    return document


async def _wait_for_profiles(
    repository: PostgresTabularProfileRepository, document: Document
) -> list[TabularColumnProfile]:
    """Return the profiles once the second task, queued before `ready`, has stored them."""
    async with asyncio.timeout(30):
        while True:
            profiles = await repository.get_by_document(document.id, document.org_id)
            if profiles:
                return profiles
            await asyncio.sleep(0.05)


async def _stored_payloads(
    qdrant: AsyncQdrantClient, document: Document
) -> list[tuple[str, dict[str, object]]]:
    """The raw `(point id, payload)` pairs Qdrant holds for `document`, in chunk order."""
    if not await qdrant.collection_exists(COLLECTION_NAME):
        return []
    points, _ = await qdrant.scroll(
        COLLECTION_NAME,
        scroll_filter=models.Filter(
            must=[
                models.FieldCondition(
                    key="doc_id", match=models.MatchValue(value=str(document.id))
                )
            ]
        ),
        limit=100,
    )
    pairs = [(str(point.id), point.payload or {}) for point in points]
    return sorted(pairs, key=lambda pair: pair[1]["index"])


async def test_uploaded_documents_become_ready(
    worker_app: Celery,
    client: AsyncClient,
    repository: PostgresDocumentRepository,
    qdrant: AsyncQdrantClient,
) -> None:
    with start_worker(worker_app, perform_ping_check=False):
        for filename in ("sample.txt", "sample.pdf", "sample.docx"):
            content = (FIXTURES_DIR / filename).read_bytes()

            document = await _upload_and_wait(client, repository, filename, content)

            assert document.status is DocumentStatus.READY
            assert document.error_reason is None
            assert await _stored_payloads(qdrant, document)


async def test_the_schema_of_an_uploaded_spreadsheet_is_persisted(
    worker_app: Celery,
    client: AsyncClient,
    repository: PostgresDocumentRepository,
    qdrant: AsyncQdrantClient,
) -> None:
    with start_worker(worker_app, perform_ping_check=False):
        for filename in ("sample.csv", "sample.xlsx"):
            content = (FIXTURES_DIR / filename).read_bytes()

            document = await _upload_and_wait(client, repository, filename, content)

            assert document.status is DocumentStatus.READY
            loader = LoaderFactory.get_loader(document.file_type)
            assert document.schema_json == loader.load(BytesIO(content), filename=filename).schema
            # Rows may be indexed by now, but nothing is stored as a passage of text.
            payloads = await _stored_payloads(qdrant, document)
            assert all(payload["kind"] == "table_row" for _, payload in payloads)


async def test_the_columns_of_an_uploaded_spreadsheet_are_profiled(
    worker_app: Celery,
    client: AsyncClient,
    repository: PostgresDocumentRepository,
    profile_repository: PostgresTabularProfileRepository,
) -> None:
    """STORY-028: both files, including every sheet of a workbook, get stored profiles."""
    workbook = Workbook()
    sales = workbook.active
    sales.title = "Sales"
    for row in (["id", "revenue"], [1, 10.5], [2, 20.0]):
        sales.append(row)
    customers = workbook.create_sheet("Customers")
    for row in (["id", "city"], [1, "Pune"]):
        customers.append(row)
    buffer = BytesIO()
    workbook.save(buffer)

    with start_worker(worker_app, perform_ping_check=False):
        document = await _upload_and_wait(client, repository, "book.xlsx", buffer.getvalue())
        of_workbook = await _wait_for_profiles(profile_repository, document)
        document = await _upload_and_wait(client, repository, "a.csv", b"qty\n1\n2\n")
        of_csv = await _wait_for_profiles(profile_repository, document)

    assert [
        (p.table_name, p.column_name, p.dtype, p.description, p.sample_values)
        for p in of_workbook
    ] == [
        ("Sales", "id", "integer", 'id in "Sales"', [1, 2]),
        ("Sales", "revenue", "float", 'revenue in "Sales"', [10.5, 20.0]),
        ("Customers", "id", "integer", 'id in "Customers"', [1]),
        ("Customers", "city", "string", 'city in "Customers"', ["Pune"]),
    ]
    assert [(p.table_name, p.column_name, p.description) for p in of_csv] == [
        (None, "qty", "qty in (none)")
    ]


async def test_the_rows_of_an_uploaded_spreadsheet_are_queryable_once_it_is_ready(
    worker_app: Celery,
    client: AsyncClient,
    repository: PostgresDocumentRepository,
    tabular_store: PostgresTabularStore,
) -> None:
    """STORY-029: every row is stored, also after processing the document again."""
    long_text = "late delivery " * 50
    csv = "id,region,revenue,note\n" + "".join(
        f"{n},{'North' if n % 2 else 'South'},{n}.5,{long_text}{n}\n" for n in range(100)
    )
    expected = [
        {
            "id": n,
            "region": "North" if n % 2 else "South",
            "revenue": n + 0.5,
            "note": f"{long_text}{n}",
        }
        for n in range(100)
    ]

    with start_worker(worker_app, perform_ping_check=False):
        document = await _upload_and_wait(client, repository, "sales.csv", csv.encode())
        assert document.status is DocumentStatus.READY
        rows = await tabular_store.query_rows(document.id, document.org_id, None)
        assert rows == expected

    # The broker delivers a task again if its worker died before acknowledging it.
    await asyncio.to_thread(
        ingestion_tasks.process_document.apply, args=[str(document.id)], throw=True
    )

    assert await tabular_store.query_rows(document.id, document.org_id, None) == expected
    assert await tabular_store.query_rows(
        document.id,
        document.org_id,
        None,
        [RowFilter("region", FilterOperator.EQ, "North")],
        Aggregation(AggregateFunction.SUM, "revenue"),
    ) == [{"sum": 2525.0}]
    assert await tabular_store.query_rows(document.id, "another-org", None) == []

    await repository.delete(document.id)
    assert await tabular_store.query_rows(document.id, document.org_id, None) == []


async def test_the_rows_of_an_uploaded_spreadsheet_are_found_by_meaning(
    worker_app: Celery,
    client: AsyncClient,
    repository: PostgresDocumentRepository,
    tabular_store: PostgresTabularStore,
    qdrant: AsyncQdrantClient,
) -> None:
    """STORY-032: uploaded rows are searchable, but not as passages for chat."""
    embedder, vectors = FakeEmbeddingProvider(), QdrantVectorStore(qdrant)
    csv = b"id,note\n1,perfect\n2,arrived late\n3,wrong colour\n"
    # The fake provider only recognizes equal texts, so ask with the text of a row.
    question = "Table: orders.csv\nid: 2\nnote: arrived late"

    with start_worker(worker_app, perform_ping_check=False):
        document = await _upload_and_wait(client, repository, "orders.csv", csv)
        assert document.status is DocumentStatus.READY
        columns = [
            TabularColumnProfile(document.id, None, c, "string", "", []) for c in ("id", "note")
        ]
        selection = ColumnSelection(None, ("note",), AnswerMode.DESCRIPTIVE, None, 0.9)
        retriever = SerializedRowRetriever(tabular_store, embedder, vectors)

        async with asyncio.timeout(30):
            while True:
                answer = await retriever.answer(
                    question, document.id, document.org_id, selection, columns
                )
                if answer.is_answered:
                    break
                await asyncio.sleep(0.05)

    assert answer.rows[0] == {"id": 2, "note": "arrived late"}
    assert answer.scores[0] == pytest.approx(1.0, abs=1e-4)
    assert (answer.row_count, len(answer.rows)) == (3, 3)
    foreign = await retriever.answer(question, document.id, "another-org", selection, columns)
    assert not foreign.is_answered

    query = await embedder.embed_query(question)
    assert await vectors.search(
        query, 5, ChunkFilter(org_id=document.org_id, doc_id=document.id)
    ) == []


async def test_an_uploaded_txt_is_queryable_in_qdrant_with_its_metadata(
    worker_app: Celery,
    client: AsyncClient,
    repository: PostgresDocumentRepository,
    qdrant: AsyncQdrantClient,
) -> None:
    """AC1: every chunk is stored with the right ids and found by its own text."""
    text = "\n\n".join(f"Paragraph {number}: " + "word " * 150 for number in range(4))

    with start_worker(worker_app, perform_ping_check=False):
        document = await _upload_and_wait(client, repository, "notes.txt", text.encode())

    assert document.status is DocumentStatus.READY
    payloads = await _stored_payloads(qdrant, document)
    assert len(payloads) > 1
    for index, (point_id, payload) in enumerate(payloads):
        assert payload["index"] == index
        assert payload["doc_id"] == str(document.id)
        assert payload["chunk_id"] == point_id == str(uuid5(document.id, str(index)))
        assert payload["org_id"] == document.org_id
        assert payload["source"] == "notes.txt"

    store, embedder = QdrantVectorStore(qdrant), FakeEmbeddingProvider()
    for point_id, payload in payloads:
        query = await embedder.embed_query(str(payload["content"]))
        (hit,) = await store.search(query, 1, ChunkFilter(org_id=document.org_id))
        assert (str(hit.chunk.id), hit.chunk.document_id) == (point_id, document.id)
        assert hit.score == pytest.approx(1.0, abs=1e-4)
        assert await store.search(query, 1, ChunkFilter(org_id="another-org")) == []


async def test_an_embedding_failure_leaves_the_document_failed_with_a_reason(
    worker_app: Celery,
    client: AsyncClient,
    repository: PostgresDocumentRepository,
    qdrant: AsyncQdrantClient,
    embedding_provider: AsyncMock,
) -> None:
    """AC2, including the real retries through the broker."""
    reason = "OpenAI embedding request failed: RateLimitError status=429"
    embedding_provider.embed_documents.side_effect = EmbeddingProviderError(reason)

    with start_worker(worker_app, perform_ping_check=False):
        document = await _upload_and_wait(client, repository, "notes.txt", b"some text")

    assert (document.status, document.error_reason) == (DocumentStatus.FAILED, reason)
    assert await _stored_payloads(qdrant, document) == []
    attempts = 1 + ingestion_tasks.process_document.max_retries
    assert embedding_provider.embed_documents.await_count == attempts
