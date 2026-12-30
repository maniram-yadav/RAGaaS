"""Unit tests for `profile_columns`, run eagerly without a broker."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.domain.generation import ILLMProvider, LLMProviderError, LLMResponse
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.processing import TabularColumnProfile
from app.workers import tabular_tasks
from app.workers.celery_app import RETRY_KWARGS, TASK_MODULES, DeadLetterTask
from app.workers.tabular_tasks import profile_columns
from tests.fakes import InMemoryDocumentRepository, InMemoryTabularProfileRepository

SCHEMA = {
    "tables": [
        {
            "name": "Sales",
            "row_count": 1,
            "columns": [{"name": "rev", "dtype": "integer", "sample_values": [1]}],
            "sample_rows": [[1]],
        }
    ]
}


@pytest.fixture
def documents() -> InMemoryDocumentRepository:
    return InMemoryDocumentRepository()


@pytest.fixture
def profiles(documents: InMemoryDocumentRepository) -> InMemoryTabularProfileRepository:
    return InMemoryTabularProfileRepository(documents)


@pytest.fixture
def llm() -> AsyncMock:
    llm = AsyncMock(spec=ILLMProvider)
    llm.generate.return_value = LLMResponse('{"1": "Monthly revenue"}')
    return llm


@pytest.fixture(autouse=True)
def dead_letters(
    monkeypatch: pytest.MonkeyPatch,
    documents: InMemoryDocumentRepository,
    profiles: InMemoryTabularProfileRepository,
    llm: AsyncMock,
) -> MagicMock:
    client = MagicMock()
    monkeypatch.setattr("app.workers.celery_app.redis.Redis.from_url", lambda url: client)
    monkeypatch.setattr(
        tabular_tasks,
        "get_repository_factory",
        lambda: SimpleNamespace(
            get_document_repository=AsyncMock(return_value=documents),
            get_tabular_profile_repository=AsyncMock(return_value=profiles),
        ),
    )
    monkeypatch.setattr(
        tabular_tasks,
        "get_llm_provider_factory",
        lambda: SimpleNamespace(get=AsyncMock(return_value=llm)),
    )
    return client.rpush


@pytest.fixture
def document(documents: InMemoryDocumentRepository) -> Document:
    return asyncio.run(
        documents.create(
            Document(
                org_id="org-1",
                filename="a.xlsx",
                file_type=".xlsx",
                storage_uri="fake://a",
                uploaded_by=uuid4(),
                schema_json=SCHEMA,
                status=DocumentStatus.READY,
            )
        )
    )


def _stored(
    profiles: InMemoryTabularProfileRepository, document: Document
) -> list[TabularColumnProfile]:
    return asyncio.run(profiles.get_by_document(document.id, "org-1"))


def test_task_follows_the_worker_conventions() -> None:
    assert profile_columns.name == "tabular.profile_columns"
    assert isinstance(profile_columns, DeadLetterTask)
    assert profile_columns.max_retries == RETRY_KWARGS["max_retries"]
    assert profile_columns.ignore_result is True
    assert tabular_tasks.__name__ in TASK_MODULES


def test_profiles_are_stored_after_a_transient_failure(
    profiles: InMemoryTabularProfileRepository,
    llm: AsyncMock,
    document: Document,
    dead_letters: MagicMock,
) -> None:
    llm.generate.side_effect = [LLMProviderError("status=429"), llm.generate.return_value]

    profile_columns.apply(args=[str(document.id)])

    (profile,) = _stored(profiles, document)
    assert (profile.table_name, profile.column_name, profile.description) == (
        "Sales",
        "rev",
        "Monthly revenue",
    )
    dead_letters.assert_not_called()


@pytest.mark.parametrize("cause", ["request fails", "answer is unusable"])
def test_a_persistent_failure_is_dead_lettered_and_leaves_the_document_ready(
    documents: InMemoryDocumentRepository,
    profiles: InMemoryTabularProfileRepository,
    llm: AsyncMock,
    document: Document,
    dead_letters: MagicMock,
    cause: str,
) -> None:
    calls_per_run = 1
    if cause == "request fails":
        llm.generate.side_effect = LLMProviderError("status=503")
    else:
        llm.generate.return_value = LLMResponse("no idea")
        calls_per_run = 2

    profile_columns.apply(args=[str(document.id)])

    assert llm.generate.await_count == calls_per_run * (1 + RETRY_KWARGS["max_retries"])
    dead_letters.assert_called()
    assert documents.status_history[document.id] == [DocumentStatus.READY]
    assert _stored(profiles, document) == []


@pytest.mark.parametrize("deleting", [False, True])
def test_a_document_deleted_while_queued_is_not_sent_to_the_llm(
    documents: InMemoryDocumentRepository,
    llm: AsyncMock,
    document: Document,
    dead_letters: MagicMock,
    deleting: bool,
) -> None:
    if deleting:
        asyncio.run(documents.update_status(document.id, DocumentStatus.DELETING))
    else:
        asyncio.run(documents.delete(document.id))

    assert profile_columns.apply(args=[str(document.id)]).successful()

    llm.generate.assert_not_awaited()
    dead_letters.assert_not_called()


def test_a_document_deleted_while_being_profiled_is_not_retried(
    documents: InMemoryDocumentRepository,
    llm: AsyncMock,
    document: Document,
    dead_letters: MagicMock,
) -> None:
    async def _generate(prompt: str, **_: object) -> LLMResponse:
        await documents.delete(document.id)
        return LLMResponse('{"1": "Monthly revenue"}')

    llm.generate.side_effect = _generate

    assert profile_columns.apply(args=[str(document.id)]).successful()

    llm.generate.assert_awaited_once()
    dead_letters.assert_not_called()
