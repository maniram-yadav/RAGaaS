"""The plans a new database starts with, stored by `app.maintenance.seed_plans`.

Names, prices and quotas are placeholders. Changing them here doesn't change
plans that are already stored. The ids must never change: they make a plan the
same one in every database, and keep a second run from adding it again.
"""

from __future__ import annotations

from uuid import UUID

from app.domain.billing.entities import Plan, PlanInterval

DEFAULT_PLANS: tuple[Plan, ...] = (
    Plan(
        id=UUID("5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0001"),
        name="Free",
        price_cents=0,
        currency="USD",
        interval=PlanInterval.MONTH,
        quotas_json={"max_docs": 10, "max_tokens_per_month": 100_000, "max_seats": 1},
    ),
    Plan(
        id=UUID("5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0002"),
        name="Pro",
        price_cents=2_900,
        currency="USD",
        interval=PlanInterval.MONTH,
        quotas_json={"max_docs": 500, "max_tokens_per_month": 2_000_000, "max_seats": 5},
    ),
    Plan(
        id=UUID("5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0003"),
        name="Enterprise",
        price_cents=29_900,
        currency="USD",
        interval=PlanInterval.MONTH,
        quotas_json={"max_docs": 10_000, "max_tokens_per_month": 50_000_000, "max_seats": 100},
    ),
)
