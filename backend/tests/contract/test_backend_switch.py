"""Switching `system_config.db.active` moves the whole application to the other
database, with no other change (the story's third acceptance criterion).

Everything between the setting and the databases is real: `ConfigService` reads
the `system_config` collection, and `RepositoryFactory` builds the repositories.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.api import deps
from app.api.documents import get_document_processing_enqueuer
from app.core.config import ConfigService, get_config_service
from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.core.settings import get_settings
from app.core.storage_factory import StorageFactory, get_storage_factory
from app.core.vector_store_factory import get_vector_store_factory
from app.domain.chat import Conversation, Message, MessageRole
from app.domain.ingestion import Document
from app.domain.processing import (
    AggregateFunction,
    Aggregation,
    FilterOperator,
    RowFilter,
    TabularColumnProfile,
)
from app.domain.users.entities import User
from app.infrastructure.db.mongo.connection import get_mongo_connection
from app.main import app
from app.workers import ingestion_tasks
from tests.fakes import InMemoryVectorStore

ORG = "org-switch"
CSV = b"product,units,price\nDesk,10,199.5\nChair,25,0.1\nDesk,2,0.2\n"


@pytest.fixture
async def config_service(
    mongo_uri: str,
    fresh_global_postgres_sessionmaker_cache: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[ConfigService]:
    """The real precedence chain, over an empty `system_config` collection."""
    database = f"switch-{uuid4().hex}"
    monkeypatch.setenv("MONGO_URI", mongo_uri)
    monkeypatch.setenv("MONGO_DB", database)
    monkeypatch.setenv("LOCAL_STORAGE_BASE_PATH", str(tmp_path))
    monkeypatch.setenv("APP_SECRET_KEY", "contract-test-secret")
    monkeypatch.delenv("DB_ACTIVE", raising=False)
    get_settings.cache_clear()
    get_mongo_connection.cache_clear()
    client: AsyncIOMotorClient = AsyncIOMotorClient(mongo_uri)
    try:
        yield ConfigService(client[database]["system_config"], get_settings())
    finally:
        client.close()
        get_mongo_connection.cache_clear()
        get_settings.cache_clear()


async def _use_every_repository(repositories: RepositoryFactory) -> tuple[UUID, UUID, UUID]:
    """Store something through all five interfaces.

    Returns the ids of the user, the document and the conversation.
    """
    user = await (await repositories.get_user_repository()).create(
        User(email="switch@example.com", hashed_password="x", name="Switch")
    )
    document = await (await repositories.get_document_repository()).create(
        Document(ORG, "a.csv", ".csv", "file:///a.csv", uploaded_by=user.id)
    )
    profiles = await repositories.get_tabular_profile_repository()
    profile = TabularColumnProfile(document.id, None, "n", "integer", "A number", [1])
    await profiles.bulk_create(document.id, ORG, [profile])
    await (await repositories.get_tabular_store()).store_rows(document.id, ORG, None, [{"n": 1}])
    conversations = await repositories.get_conversation_repository()
    conversation = await conversations.create_conversation(Conversation(ORG, user.id, "Chat"))
    await conversations.add_message(ORG, Message(conversation.id, MessageRole.USER, "Hi"))
    return user.id, document.id, conversation.id


async def _finds(
    repositories: RepositoryFactory, user_id: UUID, document_id: UUID, conversation_id: UUID
) -> list[bool]:
    """Whether each repository has what `_use_every_repository` stored."""
    users = await repositories.get_user_repository()
    documents = await repositories.get_document_repository()
    profiles = await repositories.get_tabular_profile_repository()
    rows = await repositories.get_tabular_store()
    conversations = await repositories.get_conversation_repository()
    return [
        await users.get_by_id(user_id) is not None,
        await documents.get_by_id(document_id) is not None,
        bool(await profiles.get_by_document(document_id, ORG)),
        bool(await rows.query_rows(document_id, ORG, None)),
        await conversations.get_conversation(ORG, conversation_id) is not None,
    ]


async def test_every_repository_follows_the_setting(config_service: ConfigService) -> None:
    repositories = RepositoryFactory(config_service)
    everything, nothing = [True] * 5, [False] * 5

    in_postgres = await _use_every_repository(repositories)  # The default.
    assert await _finds(repositories, *in_postgres) == everything

    await config_service.set("db", {"active": "mongo"})
    assert await _finds(repositories, *in_postgres) == nothing
    # The same email isn't taken here.
    in_mongo = await _use_every_repository(repositories)
    assert await _finds(repositories, *in_mongo) == everything

    await config_service.set("db", {"active": "postgres"})
    assert await _finds(repositories, *in_postgres) == everything
    assert await _finds(repositories, *in_mongo) == nothing


@pytest.fixture
async def client(
    config_service: ConfigService, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    """The real API and document processing. No Redis, Qdrant or broker."""
    repositories = RepositoryFactory(config_service)
    vector_stores = SimpleNamespace(get=AsyncMock(return_value=InMemoryVectorStore()))
    blacklist = SimpleNamespace(is_blacklisted=AsyncMock(return_value=False))
    monkeypatch.setattr(deps, "get_token_blacklist", lambda: blacklist)
    monkeypatch.setattr(ingestion_tasks, "get_repository_factory", lambda: repositories)
    monkeypatch.setattr(
        ingestion_tasks, "get_storage_factory", lambda: StorageFactory(config_service)
    )
    monkeypatch.setattr(ingestion_tasks, "_queue_tabular_follow_ups", AsyncMock())
    overrides = {
        get_config_service: lambda: config_service,
        get_repository_factory: lambda: repositories,
        get_storage_factory: lambda: StorageFactory(config_service),
        get_vector_store_factory: lambda: vector_stores,
        get_document_processing_enqueuer: lambda: lambda document_id: None,
    }
    app.dependency_overrides.update(overrides)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        for dependency in overrides:
            app.dependency_overrides.pop(dependency, None)


async def _signup_and_login(client: AsyncClient) -> dict[str, str]:
    credentials = {"email": "api@example.com", "password": "s3cret!!!"}
    signup = await client.post("/api/auth/signup", json={**credentials, "name": "Api"})
    assert signup.status_code == 201, signup.text
    login = await client.post(
        "/api/auth/login",
        data={"username": credentials["email"], "password": credentials["password"]},
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_the_api_works_the_same_on_both_backends(
    client: AsyncClient, config_service: ConfigService
) -> None:
    """Signup, login, upload, processing, querying and deletion."""
    repositories = RepositoryFactory(config_service)
    for active in ("postgres", "mongo"):
        await config_service.set("db", {"active": active})
        # Would be a 409 if the account of the other backend were found.
        headers = await _signup_and_login(client)

        upload = await client.post(
            "/api/documents/upload", files={"file": ("sales.csv", CSV)}, headers=headers
        )
        assert upload.status_code == 201, upload.text
        document_id = upload.json()["id"]
        await ingestion_tasks._process(UUID(document_id))

        (listed,) = (await client.get("/api/documents", headers=headers)).json()
        assert (listed["id"], listed["status"]) == (document_id, "ready")
        assert listed["schema_json"]["tables"][0]["row_count"] == 3
        store = await repositories.get_tabular_store()
        desks = [RowFilter("product", FilterOperator.EQ, "Desk")]
        total = Aggregation(AggregateFunction.SUM, "price")
        org_id = listed["org_id"]
        assert await store.query_rows(UUID(document_id), org_id, None, desks, total) == [
            {"sum": 199.7}
        ]

        deleted = await client.delete(f"/api/documents/{document_id}", headers=headers)
        assert deleted.status_code == 204, deleted.text
        assert (await client.get("/api/documents", headers=headers)).json() == []
        assert await store.query_rows(UUID(document_id), org_id, None) == []
