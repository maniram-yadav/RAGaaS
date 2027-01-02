"""Domain entities of billing (plan §4.8, §6)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from uuid import UUID


class PlanInterval(str, Enum):
    """How often a plan is paid."""

    MONTH = "month"
    YEAR = "year"


@dataclass(frozen=True, slots=True)
class Plan:
    """What a customer can subscribe to. Plans are the same for every organization."""

    #: Never generated: whoever defines a plan gives it the same id in every database.
    id: UUID
    name: str
    #: In the smallest unit of the currency, e.g. 2900 for 29 dollars.
    price_cents: int
    #: ISO 4217 code in upper case, e.g. `USD`.
    currency: str
    interval: PlanInterval
    #: Limit per quota: `max_docs`, `max_tokens_per_month` and `max_seats`. One that is
    #: missing is unlimited. Seats aren't enforced: nothing adds members to an organization.
    quotas_json: dict[str, int]
