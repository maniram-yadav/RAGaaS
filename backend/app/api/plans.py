"""`GET /api/plans` — the plans a customer can choose from. Public, like a price list."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.domain.billing import Plan, PlanInterval

router = APIRouter(tags=["billing"])


class PlanResponse(BaseModel):
    """A `Plan`."""

    id: UUID
    name: str
    price_cents: int
    currency: str
    interval: PlanInterval
    quotas_json: dict[str, int]

    @classmethod
    def from_domain(cls, plan: Plan) -> PlanResponse:
        return cls(
            id=plan.id,
            name=plan.name,
            price_cents=plan.price_cents,
            currency=plan.currency,
            interval=plan.interval,
            quotas_json=plan.quotas_json,
        )


@router.get("/api/plans", response_model=list[PlanResponse])
async def list_plans(
    repository_factory: RepositoryFactory = Depends(get_repository_factory),
) -> list[PlanResponse]:
    """Return every plan, cheapest first. Needs no account."""
    repository = await repository_factory.get_plan_repository()
    return [PlanResponse.from_domain(plan) for plan in await repository.list_all()]
