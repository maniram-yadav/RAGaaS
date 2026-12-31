"""Upload -> ask -> answer -> history over real infrastructure (STORY-023).

Postgres, Redis (token blacklist), Qdrant, local storage, bearer-token auth and
every factory's wiring are real, and so is the safety pipeline (STORY-044); the
embedding, LLM and moderation providers are offline fakes. The background task's
body is awaited directly instead of going through Celery, which
`tests/integration/documents/test_upload_processing.py` covers.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_auth_service
from app.api.documents import get_document_processing_enqueuer
from app.core.config import ConfigService, get_config_service
from app.core.embedding_provider_factory import get_embedding_provider_factory
from app.core.llm_provider_factory import get_llm_provider_factory
from app.core.moderation_provider_factory import get_moderation_provider_factory
from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.core.security import create_access_token
from app.core.settings import get_settings
from app.core.storage_factory import StorageFactory, get_storage_factory
from app.core.vector_store_factory import VectorStoreFactory, get_vector_store_factory
from app.domain.generation import ILLMProvider, LLMProviderError, LLMResponse
from app.domain.users.auth_service import AuthService
from app.domain.users.entities import User
from app.infrastructure.auth.redis_token_blacklist import RedisTokenBlacklist
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from app.main import app
from app.maintenance.orphaned_vectors import clean_up
from app.workers import ingestion_tasks
from tests.fakes import FakeEmbeddingProvider, FakeModerationProvider

QUESTION = "How long is the warranty?"
FACT = "The warranty of the Zephyr kettle lasts 27 months."


class FakeLLM(ILLMProvider):
    """Answers from the prompt's sources only, so an answer proves retrieval worked."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.fails = False

    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        self.prompts.append(prompt)
        if self.fails:
            raise LLMProviderError("down")
        if FACT in prompt:
            return LLMResponse("##Warranty\nIt lasts **27 months** [1].", tokens_used=321)
        return LLMResponse("The sources do not say.", tokens_used=45)


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
async def client(
    monkeypatch: pytest.MonkeyPatch,
    user_repository: PostgresUserRepository,
    token_blacklist: RedisTokenBlacklist,
    fresh_postgres_sessionmaker_cache: None,
    fresh_qdrant_client_cache: None,
    fresh_redis_client_cache: None,
    moderation: FakeModerationProvider,
    llm: FakeLLM,
    tmp_path: Path,
) -> AsyncIterator[AsyncClient]:
    settings = get_settings().model_copy(update={"local_storage_base_path": str(tmp_path)})
    config = ConfigService(collection=None, settings=settings)
    embeddings = SimpleNamespace(get=AsyncMock(return_value=FakeEmbeddingProvider()))
    factories = {
        "get_config_service": lambda: config,
        "get_repository_factory": lambda: RepositoryFactory(config),
        "get_storage_factory": lambda: StorageFactory(config),
        "get_vector_store_factory": lambda: VectorStoreFactory(config),
        "get_embedding_provider_factory": lambda: embeddings,
    }
    for name, factory in factories.items():
        monkeypatch.setattr(ingestion_tasks, name, factory)
    app.dependency_overrides.update(
        {
            get_auth_service: lambda: AuthService(user_repository, token_blacklist),
            get_config_service: factories["get_config_service"],
            get_repository_factory: factories["get_repository_factory"],
            get_storage_factory: factories["get_storage_factory"],
            get_vector_store_factory: factories["get_vector_store_factory"],
            get_embedding_provider_factory: factories["get_embedding_provider_factory"],
            get_llm_provider_factory: lambda: SimpleNamespace(get=AsyncMock(return_value=llm)),
            get_moderation_provider_factory: lambda: SimpleNamespace(
                get=AsyncMock(return_value=moderation)
            ),
            get_document_processing_enqueuer: lambda: lambda document_id: None,
        }
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()


async def _login(user_repository: PostgresUserRepository, org_id: str | None) -> dict[str, str]:
    """Create a user and return the headers authenticating them."""
    user = await user_repository.create(
        User(email=f"{uuid4()}@example.com", hashed_password="x", name="U", org_id=org_id)
    )
    token = create_access_token(get_settings(), subject=user.id, role="member", org_id=org_id)
    return {"Authorization": f"Bearer {token}"}


async def _upload(client: AsyncClient, headers: dict[str, str], text: str) -> dict[str, Any]:
    """Upload a document and process it; returns it once it is `ready`."""
    response = await client.post(
        "/api/documents/upload", headers=headers, files={"file": ("kettle.txt", text.encode())}
    )
    assert response.status_code == 201, response.text
    document_id = response.json()["id"]
    await ingestion_tasks._process(UUID(document_id))
    document = (await client.get(f"/api/documents/{document_id}", headers=headers)).json()
    assert document["status"] == "ready"
    return dict(document)


async def test_upload_ask_answer_history(
    client: AsyncClient, user_repository: PostgresUserRepository
) -> None:
    """The story's acceptance criterion."""
    headers = await _login(user_repository, f"org-{uuid4()}")
    document = await _upload(client, headers, FACT)

    response = await client.post("/api/chat/message", headers=headers, json={"message": QUESTION})

    assert response.status_code == 201, response.text
    conversation_id, answer = response.json()["conversation_id"], response.json()["message"]
    assert answer["content_markdown"] == (
        "## Warranty\nIt lasts **27 months** [1].\n\n## Sources\n\n- [1] `kettle.txt`"
    )
    [source] = answer["sources"]
    assert (source["document_id"], source["source"]) == (document["id"], "kettle.txt")
    assert (source["number"], source["cited"], source["table"]) == (1, True, None)
    assert answer["tokens_used"] == 321
    assert answer["latency_ms"] >= 0

    follow_up = await client.post(
        f"/api/chat/{conversation_id}/message", headers=headers, json={"message": "And then?"}
    )
    assert follow_up.status_code == 201, follow_up.text

    url = f"/api/conversations/{conversation_id}"
    history = (await client.get(url, headers=headers)).json()
    assert history["title"] == QUESTION
    question, stored_answer, *later = history["messages"]
    assert (question["role"], question["content_markdown"]) == ("user", QUESTION)
    assert (question["sources"], question["tokens_used"], question["latency_ms"]) == (None,) * 3
    assert stored_answer == answer
    assert [m["role"] for m in later] == ["user", "assistant"]
    assert later[1] == follow_up.json()["message"]
    listed = (await client.get("/api/conversations", headers=headers)).json()
    assert [c["id"] for c in listed] == [conversation_id]

    assert (await client.delete(url, headers=headers)).status_code == 204
    assert (await client.get(url, headers=headers)).status_code == 404
    assert (await client.get("/api/conversations", headers=headers)).json() == []


async def test_colleagues_share_documents_but_not_conversations_and_other_orgs_neither(
    client: AsyncClient, user_repository: PostgresUserRepository, llm: FakeLLM
) -> None:
    org = f"org-{uuid4()}"
    alice, bob = await _login(user_repository, org), await _login(user_repository, org)
    outsider = await _login(user_repository, f"org-{uuid4()}")
    await _upload(client, alice, FACT)

    async def ask(headers: dict[str, str]) -> dict[str, Any]:
        response = await client.post(
            "/api/chat/message", headers=headers, json={"message": QUESTION}
        )
        assert response.status_code == 201, response.text
        return dict(response.json())

    conversation_id = (await ask(alice))["conversation_id"]
    assert (await ask(bob))["message"]["sources"] != []
    foreign = (await ask(outsider))["message"]
    assert foreign["sources"] == []
    assert "No sources were cited" in foreign["content_markdown"]
    assert FACT not in llm.prompts[-1]

    for intruder in (bob, outsider):
        url = f"/api/conversations/{conversation_id}"
        assert (await client.get(url, headers=intruder)).status_code == 404
        assert (await client.delete(url, headers=intruder)).status_code == 404
        response = await client.post(
            f"/api/chat/{conversation_id}/message", headers=intruder, json={"message": "Q"}
        )
        assert response.status_code == 404
        listed = (await client.get("/api/conversations", headers=intruder)).json()
        assert conversation_id not in [c["id"] for c in listed]
    history = await client.get(f"/api/conversations/{conversation_id}", headers=alice)
    assert len(history.json()["messages"]) == 2


async def _ask(client: AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.post("/api/chat/message", headers=headers, json={"message": QUESTION})
    assert response.status_code == 201, response.text
    return dict(response.json()["message"])


async def test_a_deleted_document_is_no_longer_retrieved_or_cited(
    client: AsyncClient, user_repository: PostgresUserRepository, llm: FakeLLM
) -> None:
    headers = await _login(user_repository, f"org-{uuid4()}")
    document = await _upload(client, headers, FACT)
    before = await _ask(client, headers)
    assert [source["document_id"] for source in before["sources"]] == [document["id"]]
    assert FACT in llm.prompts[-1]
    url = f"/api/documents/{document['id']}"

    assert (await client.delete(url, headers=headers)).status_code == 204

    after = await _ask(client, headers)
    assert after["sources"] == []
    assert "kettle.txt" not in after["content_markdown"]
    assert FACT not in llm.prompts[-1]
    assert (await client.get(url, headers=headers)).status_code == 404


async def test_a_document_deleted_while_processing_is_not_retrieved(
    monkeypatch: pytest.MonkeyPatch,
    client: AsyncClient,
    user_repository: PostgresUserRepository,
    llm: FakeLLM,
) -> None:
    org_id = f"org-{uuid4()}"
    headers = await _login(user_repository, org_id)
    response = await client.post(
        "/api/documents/upload", headers=headers, files={"file": ("kettle.txt", FACT.encode())}
    )
    document_id = UUID(response.json()["id"])
    embed_documents = FakeEmbeddingProvider.embed_documents
    deletions: list[int] = []

    async def _delete_then_embed(
        self: FakeEmbeddingProvider, texts: list[str]
    ) -> list[list[float]]:
        deleted = await client.delete(f"/api/documents/{document_id}", headers=headers)
        deletions.append(deleted.status_code)
        return await embed_documents(self, texts)

    monkeypatch.setattr(FakeEmbeddingProvider, "embed_documents", _delete_then_embed)

    await ingestion_tasks._process(document_id)

    assert deletions == [204]
    store = await ingestion_tasks.get_vector_store_factory().get()
    assert await store.list_documents(org_id) == {}
    assert (await _ask(client, headers))["sources"] == []


async def test_cleanup_removes_vectors_left_by_earlier_deletes(
    client: AsyncClient, user_repository: PostgresUserRepository
) -> None:
    org_id, other_org = f"org-{uuid4()}", f"org-{uuid4()}"
    headers = await _login(user_repository, org_id)
    others = await _login(user_repository, other_org)
    orphan = UUID((await _upload(client, headers, FACT))["id"])
    kept = UUID((await _upload(client, headers, "Unrelated."))["id"])
    foreign = UUID((await _upload(client, others, FACT))["id"])
    repository = await ingestion_tasks.get_repository_factory().get_document_repository()
    store = await ingestion_tasks.get_vector_store_factory().get()
    # What deleting used to do: the rows go, the vectors stay.
    await repository.delete(orphan)
    await repository.delete(foreign)

    assert await clean_up(org_id, store, repository, delete=False) == {orphan: "kettle.txt"}
    assert set(await store.list_documents(org_id)) == {orphan, kept}

    await clean_up(org_id, store, repository, delete=True)

    assert set(await store.list_documents(org_id)) == {kept}
    assert set(await store.list_documents(other_org)) == {foreign}
    sources = (await _ask(client, headers))["sources"]
    assert [source["document_id"] for source in sources] == [str(kept)]
    assert await clean_up(org_id, store, repository, delete=True) == {}


async def test_a_failed_answer_keeps_the_question_and_can_be_retried(
    client: AsyncClient, user_repository: PostgresUserRepository, llm: FakeLLM
) -> None:
    headers = await _login(user_repository, None)
    await _upload(client, headers, FACT)
    llm.fails = True

    failed = await client.post("/api/chat/message", headers=headers, json={"message": QUESTION})

    assert failed.status_code == 502
    conversation_id = failed.json()["conversation_id"]
    url = f"/api/conversations/{conversation_id}"
    messages = (await client.get(url, headers=headers)).json()["messages"]
    assert [m["role"] for m in messages] == ["user"]

    llm.fails = False
    retried = await client.post(
        f"/api/chat/{conversation_id}/message", headers=headers, json={"message": QUESTION}
    )
    assert retried.status_code == 201
    assert "27 months" in retried.json()["message"]["content_markdown"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/chat/message"),
        ("POST", f"/api/chat/{uuid4()}/message"),
        ("GET", "/api/conversations"),
        ("GET", f"/api/conversations/{uuid4()}"),
        ("DELETE", f"/api/conversations/{uuid4()}"),
    ],
)
async def test_authentication_is_required(client: AsyncClient, method: str, path: str) -> None:
    body = {"message": "Q"} if method == "POST" else None

    response = await client.request(method, path, json=body)

    assert response.status_code == 401
