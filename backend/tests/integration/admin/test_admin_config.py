"""STORY-050: `/api/admin/config` over a real Postgres, MongoDB and Redis.

Requests go through the process-wide `ConfigService` and factories, as in production.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.exc import OperationalError

from app.core.config import ConfigService, get_config_service
from app.core.repository_factory import get_repository_factory
from app.core.settings import get_settings
from app.domain.admin import AdminAction, AdminAuditLog
from app.domain.users.entities import Role
from app.infrastructure.db.mongo.connection import get_mongo_connection
from app.infrastructure.db.postgres.admin_audit_log_repository import (
    PostgresAdminAuditLogRepository,
)
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker
from tests.contract.backends import build_mongo_backend, build_postgres_backend

URL = "/api/admin/config"
PASSWORD = "s3cret!!!"


async def _account(client: AsyncClient, role: Role, email: str | None = None) -> dict[str, str]:
    """Create an account in the active database and return its `Authorization` header."""
    email = email or f"{uuid4()}@example.com"
    account = {"email": email, "password": PASSWORD, "name": "Someone"}
    assert (await client.post("/api/auth/signup", json=account)).status_code == 201
    # No endpoint grants a role.
    users = await get_repository_factory().get_user_repository()
    user = await users.get_by_email(email)
    assert user is not None
    user.role = role
    await users.update(user)
    login = await client.post("/api/auth/login", data={"username": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _audited(backend: str, email: str) -> list[AdminAuditLog]:
    """What is stored in the database for this administrator."""
    database = {
        "postgres": lambda: build_postgres_backend(get_postgres_sessionmaker()),
        "mongo": lambda: build_mongo_backend(get_mongo_connection()),
    }[backend]()
    return [entry for entry in await database.audit_entries() if entry.actor_email == email]


@pytest.fixture
def email() -> str:
    return f"admin-{uuid4()}@example.com"


@pytest.fixture
async def admin(client: AsyncClient, email: str) -> dict[str, str]:
    return await _account(client, Role.ADMIN, email)


@pytest.mark.parametrize("role", [Role.MEMBER, Role.OWNER])
async def test_only_administrators_get_in(
    client: AsyncClient, other_process: ConfigService, role: Role
) -> None:
    headers = await _account(client, role)
    change = {"retrieval": {"top_k": 9}}

    assert (await client.get(URL, headers=headers)).status_code == 403
    assert (await client.put(URL, json=change, headers=headers)).status_code == 403
    # Nor does an invalid request tell them anything.
    assert (await client.put(URL, json={"x": 1}, headers=headers)).status_code == 403
    assert (await client.get(URL)).status_code == 401
    assert (await client.put(URL, json=change)).status_code == 401
    assert (await other_process.get("retrieval"))["top_k"] == 5


async def test_a_valid_write_is_persisted_visible_and_audited(
    client: AsyncClient, admin: dict[str, str], email: str, other_process: ConfigService
) -> None:
    before = (await client.get(URL, headers=admin)).json()
    storage = {"active": "s3", "s3": {"bucket": "files", "region": "eu-west-1"}}

    response = await client.put(URL, json={"storage": storage}, headers=admin)

    assert response.status_code == 200, response.text
    assert "No files were moved" in response.json()["warnings"][0]
    expected = {**before, "storage": {**before["storage"], **storage}}
    assert response.json()["config"] == expected
    assert (await client.get(URL, headers=admin)).json() == expected
    # Another process reads it from the database.
    assert await other_process.get("storage") == expected["storage"]

    me = (await client.get("/api/me", headers=admin)).json()
    (entry,) = await _audited("postgres", email)
    assert (entry.action, entry.target) == (AdminAction.CONFIG_UPDATE, "storage")
    assert str(entry.actor_id) == me["id"]
    assert entry.changes == {
        "active": {"old": "local", "new": "s3"},
        "s3.bucket": {"old": "", "new": "files"},
        "s3.region": {"old": "", "new": "eu-west-1"},
    }


@pytest.mark.parametrize(
    ("change", "loc", "message"),
    [
        ({"llm": {"active": "nope"}}, ["llm", "active"], "anthropic, azure_openai, ollama, openai"),
        ({"storage": {"active": "gcs"}}, ["storage", "active"], "storage.gcs.bucket"),
        ({"llm": {"model": None}}, ["llm", "model"], "Field required"),
        ({"llm": {"api_key": "hunter2"}}, ["llm", "api_key"], "environment"),
        ({"retrieval": {"top_k": "5"}}, ["retrieval", "top_k"], "integer"),
        ({"nope": {}}, ["nope"], "Unknown section"),
    ],
)
async def test_an_invalid_write_is_refused_with_a_clear_error(
    client: AsyncClient,
    admin: dict[str, str],
    email: str,
    other_process: ConfigService,
    change: dict[str, Any],
    loc: list[str],
    message: str,
) -> None:
    before = (await client.get(URL, headers=admin)).json()

    response = await client.put(
        URL, json={"safety": {"max_message_length": 7}, **change}, headers=admin
    )

    assert response.status_code == 422
    (problem,) = response.json()["detail"]
    assert problem["loc"] == ["body", *loc]
    assert message in problem["msg"]
    assert "hunter2" not in response.text
    assert (await client.get(URL, headers=admin)).json() == before
    assert (await other_process.get("safety"))["max_message_length"] == 4000
    assert await _audited("postgres", email) == []


async def test_switching_the_database_and_back(
    client: AsyncClient, admin: dict[str, str], email: str
) -> None:
    to_mongo, to_postgres = {"db": {"active": "mongo"}}, {"db": {"active": "postgres"}}
    response = await client.put(URL, json=to_mongo, headers=admin)
    assert response.status_code == 200, response.text
    assert "needs an account there" in response.json()["warnings"][0]

    # As the warning says: the administrator has no account there yet.
    assert (await client.get(URL, headers=admin)).status_code == 401
    in_mongo = await _account(client, Role.ADMIN, email)
    response = await client.put(URL, json=to_postgres, headers=in_mongo)
    assert response.status_code == 200, response.text
    assert (await client.get(URL, headers=admin)).json()["db"] == {"active": "postgres"}

    # Both databases have the whole story.
    for backend in ("postgres", "mongo"):
        assert [entry.changes["active"]["new"] for entry in await _audited(backend, email)] == [
            "mongo",
            "postgres",
        ]


async def test_an_unreachable_new_database_is_refused(
    client: AsyncClient, email: str, other_process: ConfigService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Postgres is down while MongoDB is active; switching would lock everyone out."""
    await other_process.set("db", {"active": "mongo"})
    admin = await _account(client, Role.ADMIN, email)
    monkeypatch.setenv("POSTGRES_PORT", "1")
    get_settings.cache_clear()
    get_postgres_sessionmaker.cache_clear()

    response = await client.put(URL, json={"db": {"active": "postgres"}}, headers=admin)

    assert response.status_code == 503
    assert "'db' could not be saved" in response.json()["detail"]
    assert (await client.get(URL, headers=admin)).json()["db"] == {"active": "mongo"}
    assert [entry.action for entry in await _audited("mongo", email)] == [
        AdminAction.CONFIG_UPDATE,
        AdminAction.CONFIG_UPDATE_FAILED,
    ]


async def test_nothing_changes_if_the_audit_log_fails(
    client: AsyncClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _fail(self: object, entry: AdminAuditLog) -> AdminAuditLog:
        raise OperationalError("INSERT", {}, Exception("disk full"))

    monkeypatch.setattr(PostgresAdminAuditLogRepository, "add", _fail)

    response = await client.put(URL, json={"retrieval": {"top_k": 9}}, headers=admin)

    assert response.status_code == 503
    assert "disk full" not in response.text
    get_config_service().invalidate()
    assert (await get_config_service().get("retrieval"))["top_k"] == 5
