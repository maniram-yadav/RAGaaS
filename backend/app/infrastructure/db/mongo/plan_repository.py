"""`MongoPlanRepository` — `IPlanRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pymongo.errors import DuplicateKeyError

from app.core.repository_factory import register_plan_repository
from app.domain.billing.entities import Plan, PlanInterval
from app.domain.billing.repository import IPlanRepository
from app.infrastructure.db.mongo.connection import PLANS, MongoConnection, get_mongo_connection
from app.infrastructure.db.mongo.json_text import from_json_text, to_json_text


def _to_entity(record: Mapping[str, Any]) -> Plan:
    return Plan(
        id=record["_id"],
        name=record["name"],
        price_cents=record["price_cents"],
        currency=record["currency"],
        interval=PlanInterval(record["interval"]),
        quotas_json=from_json_text(record["quotas_json"]),
    )


class MongoPlanRepository(IPlanRepository):
    """Motor implementation of `IPlanRepository`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection

    async def list_all(self) -> list[Plan]:
        collection = await self._connection.collection(PLANS)
        return [
            _to_entity(record)
            async for record in collection.find().sort([("price_cents", 1), ("_id", 1)])
        ]

    async def get(self, plan_id: UUID) -> Plan | None:
        collection = await self._connection.collection(PLANS)
        record = await collection.find_one({"_id": plan_id})
        return None if record is None else _to_entity(record)

    async def add_if_missing(self, plan: Plan) -> bool:
        collection = await self._connection.collection(PLANS)
        try:
            await collection.insert_one(
                {
                    "_id": plan.id,
                    "name": plan.name,
                    "price_cents": plan.price_cents,
                    "currency": plan.currency,
                    "interval": plan.interval.value,
                    "quotas_json": to_json_text(plan.quotas_json),
                }
            )
        except DuplicateKeyError:  # Only the id is unique.
            return False
        return True


@register_plan_repository("mongo")
def _build_mongo_plan_repository() -> IPlanRepository:
    """Registry builder used by `RepositoryFactory.get_plan_repository()`."""
    return MongoPlanRepository(get_mongo_connection())
