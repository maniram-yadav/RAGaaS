"""Unit tests for `TabularProcessingPipeline` (STORY-026, STORY-029)."""

from __future__ import annotations

from io import BytesIO
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from openpyxl import Workbook

from app.domain.ingestion.entities import Document
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.processing import ITabularStore, TabularProcessingPipeline
from app.domain.storage.service import IStorageService
from tests.fakes import InMemoryDocumentRepository, InMemoryTabularStore


def _pipeline(
    content: bytes,
    repository: InMemoryDocumentRepository,
    queue_profiling: AsyncMock | None = None,
    store: InMemoryTabularStore | None = None,
) -> TabularProcessingPipeline:
    storage = AsyncMock(spec=IStorageService)
    storage.read.return_value = content
    return TabularProcessingPipeline(
        storage,
        repository,
        store or InMemoryTabularStore(repository),
        queue_profiling or AsyncMock(),
    )


def _document(filename: str = "a.csv", file_type: str = ".csv") -> Document:
    return Document(
        org_id="org-1",
        filename=filename,
        file_type=file_type,
        storage_uri="fake://a",
        uploaded_by=uuid4(),
    )


async def test_run_stores_the_schema_and_a_rerun_replaces_it() -> None:
    repository = InMemoryDocumentRepository()
    document = await repository.create(_document())

    await _pipeline(b"old\n1\n", repository).run(document)
    schema = (await _pipeline(b"new\n1\n", repository).run(document)).schema

    stored = await repository.get_by_id(document.id)
    assert stored is not None
    assert stored.schema_json == schema
    assert [c["name"] for c in schema["tables"][0]["columns"]] == ["new"]


async def test_profiling_is_queued_once_the_schema_is_stored() -> None:
    repository = InMemoryDocumentRepository()
    document = await repository.create(_document())
    queued = []

    async def _queue(queued_document: Document) -> None:
        stored = await repository.get_by_id(queued_document.id)
        assert stored is not None
        queued.append((stored.id, stored.schema_json))

    content = await _pipeline(b"a\n1\n", repository, AsyncMock(side_effect=_queue)).run(document)

    assert queued == [(document.id, content.schema)]


async def test_run_stores_every_row_and_a_rerun_replaces_them() -> None:
    repository = InMemoryDocumentRepository()
    store = InMemoryTabularStore(repository)
    document = await repository.create(_document())
    csv = "id,note\n" + "".join(f"{number},{'x' * 300}\n" for number in range(8))

    for _ in range(2):
        await _pipeline(csv.encode(), repository, store=store).run(document)

    assert await store.query_rows(document.id, document.org_id, None) == [
        {"id": number, "note": "x" * 300} for number in range(8)
    ]


async def test_every_sheet_is_stored_under_its_own_name() -> None:
    repository = InMemoryDocumentRepository()
    store = InMemoryTabularStore(repository)
    document = await repository.create(_document("a.xlsx", ".xlsx"))
    workbook = Workbook()
    workbook.active.append(["region"])
    workbook.active.append(["North"])
    costs = workbook.create_sheet("Costs")
    costs.append(["region"])
    costs.append(["South"])
    buffer = BytesIO()
    workbook.save(buffer)

    content = await _pipeline(buffer.getvalue(), repository, store=store).run(document)

    assert [table["name"] for table in content.schema["tables"]] == ["Sheet", "Costs"]
    org_id = document.org_id
    assert await store.query_rows(document.id, org_id, "Sheet") == [{"region": "North"}]
    assert await store.query_rows(document.id, org_id, "Costs") == [{"region": "South"}]


async def test_a_failure_to_store_rows_is_reported_and_nothing_is_profiled() -> None:
    repository = InMemoryDocumentRepository()
    document = await repository.create(_document())
    store = AsyncMock(spec=ITabularStore)
    store.store_rows.side_effect = ConnectionError("db down")
    queue_profiling = AsyncMock()

    with pytest.raises(ConnectionError):
        await _pipeline(b"a\n1\n", repository, queue_profiling, store).run(document)

    queue_profiling.assert_not_awaited()


async def test_a_deleted_document_is_reported_and_not_profiled() -> None:
    queue_profiling = AsyncMock()

    with pytest.raises(DocumentNotFoundError):
        await _pipeline(b"a\n1\n", InMemoryDocumentRepository(), queue_profiling).run(_document())

    queue_profiling.assert_not_awaited()


async def test_a_loader_without_a_schema_is_refused() -> None:
    repository = InMemoryDocumentRepository()
    document = await repository.create(_document("a.txt", ".txt"))

    with pytest.raises(ValueError, match="extracts no schema"):
        await _pipeline(b"text", repository).run(document)
