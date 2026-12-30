"""Unit tests for `TabularProcessingPipeline` (STORY-026)."""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.domain.ingestion.entities import Document
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.processing import TabularProcessingPipeline
from app.domain.storage.service import IStorageService
from tests.fakes import InMemoryDocumentRepository


def _pipeline(
    content: bytes,
    repository: InMemoryDocumentRepository,
    queue_profiling: AsyncMock | None = None,
) -> TabularProcessingPipeline:
    storage = AsyncMock(spec=IStorageService)
    storage.read.return_value = content
    return TabularProcessingPipeline(storage, repository, queue_profiling or AsyncMock())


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
    schema = await _pipeline(b"new\n1\n", repository).run(document)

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

    schema = await _pipeline(b"a\n1\n", repository, AsyncMock(side_effect=_queue)).run(document)

    assert queued == [(document.id, schema)]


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
