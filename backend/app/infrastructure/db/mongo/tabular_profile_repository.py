"""`MongoTabularProfileRepository` — `ITabularProfileRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import islice
from typing import Any
from uuid import UUID

from pymongo import ASCENDING

from app.core.repository_factory import register_tabular_profile_repository
from app.domain.processing.column_profile import ITabularProfileRepository, TabularColumnProfile
from app.infrastructure.db.mongo.connection import (
    COLUMN_PROFILES,
    MongoConnection,
    get_mongo_connection,
)
from app.infrastructure.db.mongo.json_text import from_json_text, to_json_text
from app.infrastructure.db.mongo.record_sets import RecordSets

_INSERT_BATCH_SIZE = 2_000


def _to_entity(record: Mapping[str, Any]) -> TabularColumnProfile:
    return TabularColumnProfile(
        id=record["profile_id"],
        document_id=record["document_id"],
        table_name=record["table_name"],
        column_name=record["column_name"],
        dtype=record["dtype"],
        description=record["description"],
        sample_values=from_json_text(record["sample_values"]),
    )


def _to_record(position: int, profile: TabularColumnProfile) -> dict[str, Any]:
    return {
        # Not `_id`: a repeated run stores the same profiles before the earlier
        # ones are deleted.
        "profile_id": profile.id,
        "position": position,
        "table_name": profile.table_name,
        "column_name": profile.column_name,
        "dtype": profile.dtype,
        "description": profile.description,
        "sample_values": to_json_text(profile.sample_values),
    }


class MongoTabularProfileRepository(ITabularProfileRepository):
    """Motor implementation of `ITabularProfileRepository`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection
        self._sets = RecordSets(connection, COLUMN_PROFILES)

    async def bulk_create(
        self, document_id: UUID, org_id: str, profiles: Sequence[TabularColumnProfile]
    ) -> None:
        """See the interface. Raises `ValueError` if two profiles are of the same column."""
        if any(profile.document_id != document_id for profile in profiles):
            raise ValueError(f"Every profile must belong to document {document_id!s}")
        if len({(profile.table_name, profile.column_name) for profile in profiles}) < len(profiles):
            raise ValueError("Every column can only have one profile")
        records = (_to_record(position, profile) for position, profile in enumerate(profiles))
        batches = iter(lambda: list(islice(records, _INSERT_BATCH_SIZE)), [])
        await self._sets.replace(document_id, org_id, None, batches)

    async def get_by_document(
        self, document_id: UUID, org_id: str
    ) -> list[TabularColumnProfile]:
        async def load(run: UUID) -> list[TabularColumnProfile]:
            collection = await self._connection.collection(COLUMN_PROFILES)
            records = collection.find({"document_id": document_id, "run": run}).sort(
                "position", ASCENDING
            )
            return [_to_entity(record) async for record in records]

        return await self._sets.read(document_id, org_id, None, load) or []


@register_tabular_profile_repository("mongo")
def _build_mongo_tabular_profile_repository() -> ITabularProfileRepository:
    """Registry builder used by `RepositoryFactory.get_tabular_profile_repository()`."""
    return MongoTabularProfileRepository(get_mongo_connection())
