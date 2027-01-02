"""The chat and conversation endpoints over in-memory fakes (STORY-023).

Covers HTTP behaviour: status codes, response shapes, configuration and access
control. The flow over real infrastructure is in
`tests/integration/chat/test_chat_flow.py`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.chat import get_conversation_repository, get_pii_masking_handler
from app.api.deps import get_current_user, get_rate_limiter
from app.api.quotas import get_quota_service
from app.core.config import ConfigService, get_config_service
from app.core.embedding_provider_factory import get_embedding_provider_factory
from app.core.llm_provider_factory import get_llm_provider_factory
from app.core.moderation_provider_factory import get_moderation_provider_factory
from app.core.repository_factory import get_repository_factory
from app.core.settings import Settings
from app.core.vector_store_factory import get_vector_store_factory
from app.domain.generation import ILLMProvider, LLMProviderError, LLMResponse
from app.domain.processing import ChunkFilter, DocumentChunk, IVectorStore, ScoredChunk
from app.domain.users.entities import User
from app.main import app
from tests.fakes import (
    EmailMaskingHandler,
    FakeEmbeddingProvider,
    FakeModerationProvider,
    FakeRateLimiter,
    InMemoryConversationRepository,
    InMemoryRepositories,
    no_quotas,
)

CHUNK = DocumentChunk(uuid4(), "org-1", 0, "Revenue grew 12%.", "report.pdf", page=3)


def _user(org_id: str | None) -> User:
    return User(email="a@example.com", hashed_password="x", name="A", org_id=org_id, id=uuid4())


ALICE, BOB, OUTSIDER = _user("org-1"), _user("org-1"), _user("org-2")


def _factory(product: object) -> Callable[[], Any]:
    return lambda: SimpleNamespace(get=AsyncMock(return_value=product))


@pytest.fixture
def llm() -> AsyncMock:
    mock = AsyncMock(spec=ILLMProvider)
    mock.generate.return_value = LLMResponse("Revenue grew 12% [1].", tokens_used=150)
    return mock


@pytest.fixture
def vector_store() -> AsyncMock:
    mock = AsyncMock(spec=IVectorStore)
    mock.search.return_value = [ScoredChunk(CHUNK, 0.9)]
    return mock


@pytest.fixture
def repository() -> InMemoryConversationRepository:
    return InMemoryConversationRepository()


@pytest.fixture
async def client(
    llm: AsyncMock, vector_store: AsyncMock, repository: InMemoryConversationRepository
) -> AsyncIterator[AsyncClient]:
    config = ConfigService(collection=None, settings=Settings(_env_file=None, retrieval_top_k=4))
    app.dependency_overrides.update(
        {
            get_config_service: lambda: config,
            get_conversation_repository: lambda: repository,
            get_embedding_provider_factory: _factory(FakeEmbeddingProvider()),
            get_vector_store_factory: _factory(vector_store),
            get_repository_factory: InMemoryRepositories,
            get_llm_provider_factory: _factory(llm),
            get_moderation_provider_factory: _factory(FakeModerationProvider()),
            get_rate_limiter: FakeRateLimiter,
            get_pii_masking_handler: EmailMaskingHandler,
            get_quota_service: no_quotas,
        }
    )
    _act_as(ALICE)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()


def _act_as(user: User) -> None:
    app.dependency_overrides[get_current_user] = lambda: user


async def _ask(client: AsyncClient, message: str = "How did revenue do?") -> dict[str, Any]:
    response = await client.post("/api/chat/message", json={"message": message})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_answer_has_markdown_sources_usage_and_latency(
    client: AsyncClient, vector_store: AsyncMock
) -> None:
    body = await _ask(client)

    message = body["message"]
    assert message["role"] == "assistant"
    assert message["content_markdown"] == (
        "Revenue grew 12% [1].\n\n## Sources\n\n- [1] `report.pdf`, page 3"
    )
    assert message["sources"] == [
        {
            "number": 1,
            "cited": True,
            "document_id": str(CHUNK.document_id),
            "chunk_id": str(CHUNK.id),
            "source": "report.pdf",
            "page": 3,
            "score": 0.9,
            "table": None,
        }
    ]
    assert message["tokens_used"] == 150
    assert message["latency_ms"] >= 0
    # `retrieval.top_k` from config, and the caller's own org.
    _, top_k, filters = vector_store.search.await_args.args
    assert (top_k, filters) == (4, ChunkFilter(org_id="org-1"))


async def test_answers_stored_without_a_table_still_load(
    client: AsyncClient, repository: InMemoryConversationRepository
) -> None:
    """STORY-033A: `sources` of answers stored before it lack the key."""
    body = await _ask(client)
    stored = repository.messages[UUID(body["conversation_id"])][1]
    assert stored.sources_json is not None
    del stored.sources_json[0]["table"]

    response = await client.get(f"/api/conversations/{body['conversation_id']}")

    assert response.status_code == 200, response.text
    assert response.json()["messages"][1] == body["message"]
    assert body["message"]["sources"][0]["table"] is None


async def test_a_user_without_an_org_searches_only_their_own_documents(
    client: AsyncClient, vector_store: AsyncMock
) -> None:
    loner = _user(None)
    _act_as(loner)

    await _ask(client)

    assert vector_store.search.await_args.args[2] == ChunkFilter(org_id=str(loner.id))


async def test_history_list_and_delete(client: AsyncClient) -> None:
    first = await _ask(client, "First")
    other = await _ask(client, "Other")
    url = f"/api/conversations/{first['conversation_id']}"
    follow_up = await client.post(
        f"/api/chat/{first['conversation_id']}/message", json={"message": "Second"}
    )

    assert follow_up.status_code == 201
    assert follow_up.json()["conversation_id"] == first["conversation_id"]
    history = (await client.get(url)).json()
    assert history["title"] == "First"
    assert [m["role"] for m in history["messages"]] == ["user", "assistant"] * 2
    assert history["messages"][1] == first["message"]
    assert (history["messages"][2]["content_markdown"], history["messages"][2]["sources"]) == (
        "Second",
        None,
    )

    listed = (await client.get("/api/conversations")).json()
    assert [c["id"] for c in listed] == [first["conversation_id"], other["conversation_id"]]

    assert (await client.delete(url)).status_code == 204
    assert (await client.get(url)).status_code == 404
    assert (await client.delete(url)).status_code == 404
    assert [c["title"] for c in (await client.get("/api/conversations")).json()] == ["Other"]


@pytest.mark.parametrize("intruder", [BOB, OUTSIDER], ids=["same org", "other org"])
async def test_another_users_conversation_looks_nonexistent(
    client: AsyncClient, llm: AsyncMock, intruder: User
) -> None:
    conversation_id = (await _ask(client))["conversation_id"]
    llm.generate.reset_mock()
    _act_as(intruder)

    for target in (conversation_id, uuid4()):
        responses = [
            await client.get(f"/api/conversations/{target}"),
            await client.delete(f"/api/conversations/{target}"),
            await client.post(f"/api/chat/{target}/message", json={"message": "Q"}),
        ]
        for response in responses:
            assert response.status_code == 404
            assert response.json() == {"detail": "Conversation not found"}
    assert (await client.get("/api/conversations")).json() == []
    llm.generate.assert_not_awaited()

    _act_as(ALICE)
    history = await client.get(f"/api/conversations/{conversation_id}")
    assert len(history.json()["messages"]) == 2


async def test_failed_generation_is_a_502_naming_the_conversation_to_retry_in(
    client: AsyncClient, llm: AsyncMock
) -> None:
    llm.generate.side_effect = LLMProviderError("OpenAI generation request failed: status=429")

    response = await client.post("/api/chat/message", json={"message": "Q"})

    assert response.status_code == 502
    body = response.json()
    assert body["detail"] == "The answer could not be generated. Please try again."
    history = await client.get(f"/api/conversations/{body['conversation_id']}")
    assert [m["role"] for m in history.json()["messages"]] == ["user"]


async def test_a_missing_api_key_is_a_503_and_stores_nothing(
    client: AsyncClient, repository: InMemoryConversationRepository
) -> None:
    app.dependency_overrides[get_llm_provider_factory] = lambda: SimpleNamespace(
        get=AsyncMock(side_effect=LLMProviderError("OPENAI_API_KEY is not set"))
    )

    response = await client.post("/api/chat/message", json={"message": "Q"})

    assert (response.status_code, response.json()) == (503, {"detail": "Chat is not available"})
    assert repository.conversations == {}
    # Reading history doesn't need the providers.
    assert (await client.get("/api/conversations")).status_code == 200


@pytest.mark.parametrize("body", [{}, {"message": ""}, {"message": " \n\t"}, {"message": None}])
async def test_a_blank_message_is_rejected_and_stores_nothing(
    client: AsyncClient, repository: InMemoryConversationRepository, body: dict[str, Any]
) -> None:
    response = await client.post("/api/chat/message", json=body)

    assert response.status_code == 422
    assert repository.conversations == {}
