"""`PostgresPlanRepository` — `IPlanRepository` on PostgreSQL.

Self-registers under `"postgres"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_plan_repository
from app.domain.billing.entities import Plan, PlanInterval
from app.domain.billing.repository import IPlanRepository
from app.infrastructure.db.postgres.models import PlanModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker


def _to_entity(row: PlanModel) -> Plan:
    return Plan(
        id=row.id,
        name=row.name,
        price_cents=row.price_cents,
        currency=row.currency,
        interval=PlanInterval(row.interval),
        quotas_json=row.quotas_json,
    )


class PostgresPlanRepository(IPlanRepository):
    """SQLAlchemy 2.0 async implementation of `IPlanRepository`."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def list_all(self) -> list[Plan]:
        async with self._sessionmaker() as session:
            rows = await session.scalars(
                select(PlanModel).order_by(PlanModel.price_cents, PlanModel.id)
            )
            return [_to_entity(row) for row in rows]

    async def get(self, plan_id: UUID) -> Plan | None:
        async with self._sessionmaker() as session:
            row = await session.get(PlanModel, plan_id)
            return None if row is None else _to_entity(row)

    async def add_if_missing(self, plan: Plan) -> bool:
        statement = (
            insert(PlanModel)
            .values(
                id=plan.id,
                name=plan.name,
                price_cents=plan.price_cents,
                currency=plan.currency,
                interval=plan.interval.value,
                quotas_json=plan.quotas_json,
            )
            .on_conflict_do_nothing(index_elements=[PlanModel.id])
            .returning(PlanModel.id)
        )
        async with self._sessionmaker() as session:
            stored = await session.scalar(statement)
            await session.commit()
            return stored is not None


@register_plan_repository("postgres")
def _build_postgres_plan_repository() -> IPlanRepository:
    """Registry builder used by `RepositoryFactory.get_plan_repository()`."""
    return PostgresPlanRepository(get_postgres_sessionmaker())
