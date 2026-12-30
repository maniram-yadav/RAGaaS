"""The orphaned vector cleanup: reports first, stays in one org, safe to repeat."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.domain.ingestion.entities import Document
from app.domain.processing import DocumentChunk, VectorStoreError
from app.maintenance import orphaned_vectors
from app.maintenance.orphaned_vectors import clean_up, main
from tests.fakes import InMemoryDocumentRepository, InMemoryVectorStore


@pytest.fixture
def vector_store() -> InMemoryVectorStore:
    return InMemoryVectorStore()


@pytest.fixture
def repository() -> InMemoryDocumentRepository:
    return InMemoryDocumentRepository()


async def _store(vector_store: InMemoryVectorStore, org_id: str, source: str) -> UUID:
    chunk = DocumentChunk(uuid4(), org_id, 0, "text", source)
    await vector_store.upsert([chunk], [[1.0]])
    return chunk.document_id


async def test_reports_without_removing_unless_asked(
    vector_store: InMemoryVectorStore,
    repository: InMemoryDocumentRepository,
    capsys: pytest.CaptureFixture[str],
) -> None:
    existing = await _store(vector_store, "org-1", "kept.txt")
    await repository.create(
        Document("org-1", "kept.txt", ".txt", "fake://kept", uuid4(), id=existing)
    )
    orphan = await _store(vector_store, "org-1", "gone.txt")
    foreign = await _store(vector_store, "org-2", "foreign.txt")

    assert await clean_up("org-1", vector_store, repository, delete=False) == {orphan: "gone.txt"}

    report = capsys.readouterr().out
    assert "1 documents in the database, 2 with vectors, 1 of those orphaned" in report
    assert f"{orphan}  gone.txt" in report
    assert "foreign.txt" not in report
    assert len(vector_store.stored) == 3

    assert await clean_up("org-1", vector_store, repository, delete=True) == {orphan: "gone.txt"}
    # org-2's orphan is only removed when org-2 is asked for.
    assert {chunk.document_id for chunk, _ in vector_store.stored.values()} == {existing, foreign}
    assert await clean_up("org-1", vector_store, repository, delete=True) == {}


async def test_a_failed_run_can_be_repeated(
    monkeypatch: pytest.MonkeyPatch,
    vector_store: InMemoryVectorStore,
    repository: InMemoryDocumentRepository,
) -> None:
    await _store(vector_store, "org-1", "gone.txt")
    with monkeypatch.context() as patch:
        patch.setattr(vector_store, "delete", AsyncMock(side_effect=VectorStoreError("down")))
        with pytest.raises(VectorStoreError):
            await clean_up("org-1", vector_store, repository, delete=True)

    await clean_up("org-1", vector_store, repository, delete=True)

    assert vector_store.stored == {}


def _wire(
    monkeypatch: pytest.MonkeyPatch,
    vector_store: InMemoryVectorStore,
    repository: InMemoryDocumentRepository,
) -> None:
    monkeypatch.setattr(
        orphaned_vectors,
        "get_vector_store_factory",
        lambda: SimpleNamespace(get=AsyncMock(return_value=vector_store)),
    )
    monkeypatch.setattr(
        orphaned_vectors,
        "get_repository_factory",
        lambda: SimpleNamespace(get_document_repository=AsyncMock(return_value=repository)),
    )


@pytest.mark.parametrize(("flags", "remaining"), [([], 1), (["--delete"], 0)])
def test_command_line_removes_only_with_the_flag(
    monkeypatch: pytest.MonkeyPatch,
    vector_store: InMemoryVectorStore,
    repository: InMemoryDocumentRepository,
    flags: list[str],
    remaining: int,
) -> None:
    _wire(monkeypatch, vector_store, repository)
    chunk = DocumentChunk(uuid4(), "org-1", 0, "text", "gone.txt")
    vector_store.stored[chunk.id] = (chunk, [1.0])

    main(["--org-id", "org-1", *flags])

    assert len(vector_store.stored) == remaining


@pytest.mark.parametrize("argv", [[], ["--org-id", " "], ["--delete"]])
def test_command_line_requires_an_org(
    monkeypatch: pytest.MonkeyPatch,
    vector_store: InMemoryVectorStore,
    repository: InMemoryDocumentRepository,
    argv: list[str],
) -> None:
    _wire(monkeypatch, vector_store, repository)

    with pytest.raises(SystemExit):
        main(argv)
