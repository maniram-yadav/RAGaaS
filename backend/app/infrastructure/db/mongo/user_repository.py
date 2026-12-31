"""`MongoUserRepository` — `IUserRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.repository_factory import register_user_repository
from app.domain.users.entities import Role, User
from app.domain.users.errors import UserAlreadyExistsError, UserNotFoundError
from app.domain.users.repository import IUserRepository
from app.infrastructure.db.mongo.connection import (
    USERS,
    MongoConnection,
    get_mongo_connection,
    insert_with_server_time,
)


def _to_entity(record: Mapping[str, Any]) -> User:
    return User(
        id=record["_id"],
        email=record["email"],
        hashed_password=record["hashed_password"],
        name=record["name"],
        role=Role(record["role"]),
        org_id=record["org_id"],
        created_at=record["created_at"],
        updated_at=record["updated_at"],
    )


def _to_fields(user: User) -> dict[str, Any]:
    return {
        "email": user.email,
        "hashed_password": user.hashed_password,
        "name": user.name,
        "role": Role(user.role).value,
        "org_id": user.org_id,
    }


class MongoUserRepository(IUserRepository):
    """Motor implementation of `IUserRepository`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection

    async def create(self, user: User) -> User:
        users = await self._connection.collection(USERS)
        try:
            return _to_entity(
                await insert_with_server_time(
                    users, user.id, _to_fields(user), ("created_at", "updated_at")
                )
            )
        except DuplicateKeyError as exc:
            raise UserAlreadyExistsError(user.email) from exc

    async def get_by_id(self, user_id: UUID) -> User | None:
        users = await self._connection.collection(USERS)
        record = await users.find_one({"_id": user_id})
        return _to_entity(record) if record is not None else None

    async def get_by_email(self, email: str) -> User | None:
        users = await self._connection.collection(USERS)
        record = await users.find_one({"email": email})
        return _to_entity(record) if record is not None else None

    async def update(self, user: User) -> User:
        users = await self._connection.collection(USERS)
        try:
            record = await users.find_one_and_update(
                {"_id": user.id},
                {"$set": _to_fields(user), "$currentDate": {"updated_at": True}},
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError as exc:
            raise UserAlreadyExistsError(user.email) from exc
        if record is None:
            raise UserNotFoundError(user.id)
        return _to_entity(record)

    async def delete(self, user_id: UUID) -> None:
        users = await self._connection.collection(USERS)
        result = await users.delete_one({"_id": user_id})
        if not result.deleted_count:
            raise UserNotFoundError(user_id)


@register_user_repository("mongo")
def _build_mongo_user_repository() -> IUserRepository:
    """Registry builder used by `RepositoryFactory.get_user_repository()`."""
    return MongoUserRepository(get_mongo_connection())
