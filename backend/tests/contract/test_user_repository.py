"""The contract of `IUserRepository`."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from app.domain.users.entities import Role, User
from app.domain.users.errors import UserAlreadyExistsError, UserNotFoundError
from app.domain.users.repository import IUserRepository
from app.infrastructure.db.mongo.user_repository import MongoUserRepository
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from tests.contract.backends import Backend, OnMongo, OnPostgres
from tests.contract.framework import Contract


def _user(**overrides: object) -> User:
    values: dict[str, object] = {
        "email": f"{uuid4()}@example.com",
        "hashed_password": "hashed",
        "name": "Alice",
        **overrides,
    }
    return User(**values)  # type: ignore[arg-type]


class UserRepositoryContract(Contract):
    interface = IUserRepository

    @pytest.fixture
    def subject(self, backend: Backend) -> IUserRepository:
        return backend.users

    async def test_create_round_trip(self, backend: Backend) -> None:
        user = _user(name="$name", role=Role.OWNER, org_id="org-1")

        created = await backend.users.create(user)

        assert (created.id, created.email, created.hashed_password, created.name) == (
            user.id,
            user.email,
            "hashed",
            "$name",
        )
        assert (created.role, created.org_id) == (Role.OWNER, "org-1")
        assert created.created_at == created.updated_at
        assert created.created_at.tzinfo is not None
        assert await backend.users.get_by_id(user.id) == created
        assert await backend.users.get_by_email(user.email) == created

    async def test_defaults(self, backend: Backend) -> None:
        created = await backend.users.create(_user())

        assert (created.role, created.org_id) == (Role.MEMBER, None)

    async def test_missing_users(self, backend: Backend) -> None:
        assert await backend.users.get_by_id(uuid4()) is None
        assert await backend.users.get_by_email("nobody@example.com") is None
        with pytest.raises(UserNotFoundError):
            await backend.users.update(_user())
        with pytest.raises(UserNotFoundError):
            await backend.users.delete(uuid4())

    async def test_an_email_can_only_be_taken_once(self, backend: Backend) -> None:
        first, second = _user(), _user()
        await backend.users.create(first)
        await backend.users.create(second)

        with pytest.raises(UserAlreadyExistsError):
            await backend.users.create(_user(email=first.email))
        second.email = first.email
        with pytest.raises(UserAlreadyExistsError):
            await backend.users.update(second)

        kept = await backend.users.get_by_email(first.email)
        assert kept is not None
        assert kept.id == first.id

    async def test_concurrent_signups_with_one_email(self, backend: Backend) -> None:
        email = f"{uuid4()}@example.com"

        results = await asyncio.gather(
            *(backend.users.create(_user(email=email)) for _ in range(5)), return_exceptions=True
        )

        assert sum(isinstance(result, User) for result in results) == 1
        assert sum(isinstance(result, UserAlreadyExistsError) for result in results) == 4

    async def test_an_id_is_never_overwritten(self, backend: Backend) -> None:
        created = await backend.users.create(_user())

        with pytest.raises(UserAlreadyExistsError):
            await backend.users.create(_user(id=created.id))

        assert await backend.users.get_by_id(created.id) == created

    async def test_update(self, backend: Backend) -> None:
        created = await backend.users.create(_user())
        await asyncio.sleep(0.01)
        changed = _user(id=created.id, name="Bob", role=Role.ADMIN, org_id="org-2")

        updated = await backend.users.update(changed)

        assert (updated.email, updated.name, updated.role, updated.org_id) == (
            changed.email,
            "Bob",
            Role.ADMIN,
            "org-2",
        )
        assert updated.created_at == created.created_at
        assert updated.updated_at > created.updated_at
        assert await backend.users.get_by_id(created.id) == updated

    async def test_delete(self, backend: Backend) -> None:
        user, kept = await backend.users.create(_user()), await backend.users.create(_user())

        await backend.users.delete(user.id)

        assert await backend.users.get_by_id(user.id) is None
        assert await backend.users.get_by_id(kept.id) == kept


class TestPostgresUserRepository(OnPostgres, UserRepositoryContract):
    implementation = PostgresUserRepository


class TestMongoUserRepository(OnMongo, UserRepositoryContract):
    implementation = MongoUserRepository
