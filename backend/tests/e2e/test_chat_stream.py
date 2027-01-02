"""The streaming chat endpoints over in-memory fakes (STORY-024A).

Covers the wire format, error events and statuses. `ASGITransport` collects the
whole body first, so incremental delivery and disconnects over a real socket are
in `tests/integration/chat/test_chat_stream.py`.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable, MutableMapping
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response

from app.api.chat import (
    _EventStreamResponse,
    get_conversation_repository,
    get_pii_masking_handler,
)
from app.api.deps import get_auth_service, get_current_user, get_rate_limiter
from app.api.quotas import get_quota_service
from app.core.config import ConfigService, get_config_service
from app.core.embedding_provider_factory import get_embedding_provider_factory
from app.core.llm_provider_factory import get_llm_provider_factory
from app.core.moderation_provider_factory import get_moderation_provider_factory
from app.core.repository_factory import get_repository_factory
from app.core.settings import Settings
from app.core.vector_store_factory import get_vector_store_factory
from app.domain.chat import Message, MessageRole
from app.domain.generation import LLMProviderError, LLMResponse
from app.domain.processing import DocumentChunk, IVectorStore, ScoredChunk, VectorStoreError
from app.domain.users.entities import User
from app.main import app
from tests.fakes import (
    EmailMaskingHandler,
    FakeEmbeddingProvider,
    FakeModerationProvider,
    FakeRateLimiter,
    InMemoryConversationRepository,
    InMemoryRepositories,
    StreamingLLM,
    no_quotas,
    parse_events,
)

URL = "/api/chat/message/stream"
CHUNK = DocumentChunk(uuid4(), "org-1", 0, "Revenue grew 12%.", "report.pdf", page=3)
ALICE, BOB = (
    User(email=f"{name}@example.com", hashed_password="x", name=name, org_id="org-1", id=uuid4())
    for name in ("alice", "bob")
)


def _factory(product: object) -> Callable[[], Any]:
    return lambda: SimpleNamespace(get=AsyncMock(return_value=product))


def _use_llm(llm: object) -> None:
    app.dependency_overrides[get_llm_provider_factory] = _factory(llm)


@pytest.fixture
def repository() -> InMemoryConversationRepository:
    return InMemoryConversationRepository()


@pytest.fixture
def vector_store() -> AsyncMock:
    mock = AsyncMock(spec=IVectorStore)
    mock.search.return_value = [ScoredChunk(CHUNK, 0.9)]
    return mock


@pytest.fixture
async def client(
    repository: InMemoryConversationRepository, vector_store: AsyncMock
) -> AsyncIterator[AsyncClient]:
    config = ConfigService(collection=None, settings=Settings(_env_file=None))
    app.dependency_overrides.update(
        {
            get_current_user: lambda: ALICE,
            get_config_service: lambda: config,
            get_conversation_repository: lambda: repository,
            get_embedding_provider_factory: _factory(FakeEmbeddingProvider()),
            get_vector_store_factory: _factory(vector_store),
            get_repository_factory: InMemoryRepositories,
            get_moderation_provider_factory: _factory(FakeModerationProvider()),
            get_rate_limiter: FakeRateLimiter,
            get_pii_masking_handler: EmailMaskingHandler,
            get_quota_service: no_quotas,
        }
    )
    _use_llm(StreamingLLM("##Growth\n", "Revenue “grew”\u2028", "12% [1]."))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()


async def _stream(client: AsyncClient, url: str = URL) -> Response:
    return await client.post(url, json={"message": "How did revenue do?"})


async def test_wire_format(client: AsyncClient) -> None:
    response = await _stream(client)

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    blocks = response.text.split("\n\n")
    assert blocks[1] == 'event: delta\ndata: {"text": "##Growth\\n"}'
    assert response.content.isascii()

    (first, start), *deltas, (last, done) = parse_events(response.text)
    assert (first, last) == ("conversation", "done")
    assert deltas == [
        ("delta", {"text": "##Growth\n"}),
        ("delta", {"text": "Revenue “grew”\u2028"}),
        ("delta", {"text": "12% [1]."}),
    ]
    assert start == {"conversation_id": done["conversation_id"]}
    message = done["message"]
    # Validated and cited, unlike the deltas.
    assert message["content_markdown"] == (
        "## Growth\nRevenue “grew”\u202812% [1].\n\n## Sources\n\n- [1] `report.pdf`, page 3"
    )
    assert [(s["number"], s["cited"], s["source"]) for s in message["sources"]] == [
        (1, True, "report.pdf")
    ]
    assert message["tokens_used"] == 150

    history = await client.get(f"/api/conversations/{done['conversation_id']}")
    assert history.json()["messages"][1] == message


async def test_done_has_the_same_body_as_the_non_streaming_answer(client: AsyncClient) -> None:
    def comparable(body: dict[str, Any]) -> dict[str, Any]:
        varying = {"id": None, "created_at": None, "latency_ms": None}
        return {**body, "conversation_id": None, "message": {**body["message"], **varying}}

    text = "Revenue grew 12% [1]."
    _use_llm(StreamingLLM("Revenue ", "grew 12% [1]."))
    _, done = parse_events((await _stream(client)).text)[-1]
    _use_llm(SimpleNamespace(generate=AsyncMock(return_value=LLMResponse(text, 150))))
    plain = await _stream(client, "/api/chat/message")

    assert plain.status_code == 201, plain.text
    assert comparable(done) == comparable(plain.json())


async def test_a_follow_up_streams_into_the_same_conversation(client: AsyncClient) -> None:
    conversation_id = parse_events((await _stream(client)).text)[0][1]["conversation_id"]

    events = parse_events(
        (await _stream(client, f"/api/chat/{conversation_id}/message/stream")).text
    )

    assert events[0] == ("conversation", {"conversation_id": conversation_id})
    assert events[-1][1]["conversation_id"] == conversation_id
    history = (await client.get(f"/api/conversations/{conversation_id}")).json()
    assert [m["role"] for m in history["messages"]] == ["user", "assistant"] * 2


async def _assert_error_event(client: AsyncClient, deltas: int) -> None:
    """The stream ends in `error`, and only the question is stored."""
    response = await _stream(client)
    assert response.status_code == 200
    events = parse_events(response.text)
    assert [name for name, _ in events] == ["conversation", *["delta"] * deltas, "error"]
    conversation_id = events[0][1]["conversation_id"]
    assert events[-1][1] == {
        "detail": "The answer could not be generated. Please try again.",
        "conversation_id": conversation_id,
    }
    history = (await client.get(f"/api/conversations/{conversation_id}")).json()
    assert [m["role"] for m in history["messages"]] == ["user"]


@pytest.mark.parametrize("error", [LLMProviderError("secret"), ValueError("secret")])
async def test_a_failure_mid_stream_is_an_error_event(
    client: AsyncClient, error: Exception
) -> None:
    """An unforeseen error, too, must not just break the stream off."""
    _use_llm(StreamingLLM("Half an ", "ans", error))

    await _assert_error_event(client, deltas=2)


async def test_failed_retrieval_and_unusable_answers_are_error_events(
    client: AsyncClient, vector_store: AsyncMock
) -> None:
    _use_llm(StreamingLLM("```markdown\n", "```"))
    await _assert_error_event(client, deltas=2)

    vector_store.search.side_effect = VectorStoreError("down")
    await _assert_error_event(client, deltas=0)


async def test_a_failure_to_store_the_answer_is_an_error_event(
    client: AsyncClient, repository: InMemoryConversationRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_message = repository.add_message

    async def only_questions(org_id: str, message: Message) -> Message:
        if message.role is MessageRole.ASSISTANT:
            raise ConnectionError("database is down")
        return await add_message(org_id, message)

    monkeypatch.setattr(repository, "add_message", only_questions)

    await _assert_error_event(client, deltas=3)


async def test_a_conversation_deleted_while_streaming_ends_in_an_error_event(
    client: AsyncClient, repository: InMemoryConversationRepository
) -> None:
    class DeletingLLM(StreamingLLM):
        async def stream(self, prompt: str, **_: Any) -> AsyncGenerator[str | LLMResponse, None]:
            yield "Hi"
            repository.conversations.clear()
            yield LLMResponse("Hi")

    _use_llm(DeletingLLM())

    events = parse_events((await _stream(client)).text)

    assert [name for name, _ in events] == ["conversation", "delta", "error"]


async def test_failures_known_beforehand_keep_their_status_and_store_nothing(
    client: AsyncClient, repository: InMemoryConversationRepository
) -> None:
    for body in ({}, {"message": " \n"}):
        assert (await client.post(URL, json=body)).status_code == 422
    assert (await _stream(client, "/api/chat/not-a-uuid/message/stream")).status_code == 422

    app.dependency_overrides[get_llm_provider_factory] = lambda: SimpleNamespace(
        get=AsyncMock(side_effect=LLMProviderError("OPENAI_API_KEY is not set"))
    )
    response = await _stream(client)
    assert (response.status_code, response.json()) == (503, {"detail": "Chat is not available"})
    assert repository.conversations == {}


async def test_missing_and_foreign_conversations_are_a_404(client: AsyncClient) -> None:
    conversation_id = parse_events((await _stream(client)).text)[0][1]["conversation_id"]
    app.dependency_overrides[get_current_user] = lambda: BOB
    llm = StreamingLLM("x")
    _use_llm(llm)

    for target in (conversation_id, uuid4()):
        response = await _stream(client, f"/api/chat/{target}/message/stream")
        assert response.status_code == 404
        assert response.json() == {"detail": "Conversation not found"}
    assert llm.prompts == []


@pytest.mark.parametrize("url", [URL, f"/api/chat/{uuid4()}/message/stream"])
async def test_authentication_is_required(client: AsyncClient, url: str) -> None:
    del app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_auth_service] = lambda: None

    assert (await _stream(client, url)).status_code == 401


async def test_a_disconnect_during_a_write_closes_the_events() -> None:
    """The generator is then suspended at a `yield`, where cancelling can't reach it."""
    closed = asyncio.Event()
    writing = asyncio.Event()

    async def events() -> AsyncGenerator[str, None]:
        try:
            yield "event: delta\ndata: {}\n\n"
        finally:
            closed.set()

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.body":
            writing.set()
            await asyncio.Event().wait()  # a client that stopped reading

    async def receive() -> MutableMapping[str, Any]:
        await writing.wait()
        return {"type": "http.disconnect"}

    generator = events()  # this reference rules out clean-up by garbage collection
    await asyncio.wait_for(_EventStreamResponse(generator)({"type": "http"}, receive, send), 5)

    assert closed.is_set()
