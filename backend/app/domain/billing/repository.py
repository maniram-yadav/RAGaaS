"""`IPlanRepository` — where the plans are kept."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.billing.entities import Plan


class IPlanRepository(ABC):
    """Persistence contract for `Plan`. Not scoped by organization: plans are public."""

    @abstractmethod
    async def list_all(self) -> list[Plan]:
        """Return every plan, cheapest first, and those with the same price by id."""

    @abstractmethod
    async def add_if_missing(self, plan: Plan) -> bool:
        """Store `plan`, unless there is one with its id, which stays as it is.

        Returns:
            Whether the plan was stored.
        """
