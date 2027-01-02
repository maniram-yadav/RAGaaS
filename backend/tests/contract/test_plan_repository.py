"""The contract of `IPlanRepository`."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from app.domain.billing import IPlanRepository, Plan, PlanInterval
from app.domain.billing.default_plans import DEFAULT_PLANS
from app.infrastructure.db.mongo.plan_repository import MongoPlanRepository
from app.infrastructure.db.postgres.plan_repository import PostgresPlanRepository
from app.maintenance.seed_plans import seed
from tests.contract.backends import Backend, OnMongo, OnPostgres
from tests.contract.framework import Contract


def _plan(**overrides: object) -> Plan:
    values: dict[str, object] = {
        "id": uuid4(),
        "name": "Team",
        "price_cents": 1_999,
        "currency": "EUR",
        "interval": PlanInterval.YEAR,
        "quotas_json": {"max_docs": 5, "max_tokens_per_month": 2**40, "max_seats": 2},
        **overrides,
    }
    return Plan(**values)  # type: ignore[arg-type]


async def _stored(backend: Backend, *ids: UUID) -> list[Plan]:
    """Those of `ids` that are stored, in the listed order. Postgres tests share a database."""
    return [plan for plan in await backend.plans.list_all() if plan.id in ids]


class PlanRepositoryContract(Contract):
    interface = IPlanRepository

    @pytest.fixture
    def subject(self, backend: Backend) -> IPlanRepository:
        return backend.plans

    async def test_a_plan_is_kept_with_all_values(self, backend: Backend) -> None:
        plan = _plan(name="$name é")

        assert await backend.plans.add_if_missing(plan) is True

        (stored,) = await _stored(backend, plan.id)
        assert stored == plan
        assert isinstance(stored.interval, PlanInterval)

    async def test_a_plan_is_found_by_its_id(self, backend: Backend) -> None:
        plan = _plan()
        await backend.plans.add_if_missing(plan)
        await backend.plans.add_if_missing(_plan())

        assert await backend.plans.get(plan.id) == plan
        assert await backend.plans.get(uuid4()) is None

    async def test_an_existing_plan_is_not_changed(self, backend: Backend) -> None:
        plan = _plan()
        await backend.plans.add_if_missing(plan)

        again = await backend.plans.add_if_missing(replace(plan, name="New", price_cents=1))

        assert again is False
        assert await _stored(backend, plan.id) == [plan]

    async def test_plans_may_share_a_name(self, backend: Backend) -> None:
        monthly, yearly = _plan(interval=PlanInterval.MONTH, price_cents=1), _plan(price_cents=2)

        assert await backend.plans.add_if_missing(monthly)
        assert await backend.plans.add_if_missing(yearly)

        assert await _stored(backend, monthly.id, yearly.id) == [monthly, yearly]

    async def test_the_cheapest_comes_first(self, backend: Backend) -> None:
        # Ids on both sides of the sign bit, in case one is compared as a number.
        low, high = UUID(int=uuid4().int >> 1), UUID(int=uuid4().int | 1 << 127)
        plans = [_plan(price_cents=0), _plan(id=low), _plan(id=high), _plan(price_cents=10_000)]
        for plan in reversed(plans):
            await backend.plans.add_if_missing(plan)

        assert await _stored(backend, *(plan.id for plan in plans)) == plans

    async def test_only_one_of_simultaneous_writes_stores_the_plan(self, backend: Backend) -> None:
        plan = _plan()

        results = await asyncio.gather(*(backend.plans.add_if_missing(plan) for _ in range(5)))

        assert sorted(results) == [False] * 4 + [True]
        assert await _stored(backend, plan.id) == [plan]

    async def test_seeding_twice_stores_the_default_plans_once(self, backend: Backend) -> None:
        assert await seed(backend.plans) == len(DEFAULT_PLANS)
        assert await seed(backend.plans) == 0

        ids = [plan.id for plan in DEFAULT_PLANS]
        assert await _stored(backend, *ids) == list(DEFAULT_PLANS)


class TestPostgresPlanRepository(OnPostgres, PlanRepositoryContract):
    implementation = PostgresPlanRepository


class TestMongoPlanRepository(OnMongo, PlanRepositoryContract):
    implementation = MongoPlanRepository
