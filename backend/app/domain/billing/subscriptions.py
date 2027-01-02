"""`Subscription` and `Invoice`: what is stored about a sale (plan §4.8, §6).

Both are copies of what a payment provider reports. `app.domain.billing.payments`
has the reports themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

from app.domain.billing.payments import InvoiceStatus, SubscriptionStatus

#: The order in which a sale goes through the states. Providers' clocks can be too
#: coarse to tell which of two reports is newer, and then this decides.
_PROGRESS: dict[SubscriptionStatus | InvoiceStatus, int] = {
    SubscriptionStatus.PENDING: 0,
    SubscriptionStatus.TRIALING: 1,
    SubscriptionStatus.ACTIVE: 1,
    SubscriptionStatus.PAST_DUE: 1,
    SubscriptionStatus.SUSPENDED: 1,
    SubscriptionStatus.CANCELED: 2,
    InvoiceStatus.DRAFT: 0,
    InvoiceStatus.OPEN: 1,
    InvoiceStatus.UNCOLLECTIBLE: 2,
    InvoiceStatus.PAID: 3,
    InvoiceStatus.VOID: 3,
}


def replaceable_statuses(status: SubscriptionStatus | InvoiceStatus) -> list[str]:
    """The stored statuses that a report of `status` with the same `reported_at` replaces.

    All but the more advanced ones: nothing goes back to waiting for the first
    payment, and a subscription that is over or an invoice that is paid stays so.
    """
    return [
        other.value
        for other, progress in _PROGRESS.items()
        if type(other) is type(status) and progress <= _PROGRESS[status]
    ]


@dataclass(frozen=True, slots=True)
class Subscription:
    """A plan sold to an organization."""

    org_id: str
    plan_id: UUID
    #: The name of the provider that sold it, which may no longer be the active one.
    provider: str
    provider_subscription_id: str
    status: SubscriptionStatus
    #: Until when it is paid. `None` if the provider gives no date.
    current_period_end: datetime | None
    #: When the provider reported this state (`WebhookEvent.occurred_at`), by its clock.
    reported_at: datetime
    id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True, slots=True)
class Invoice:
    """An invoice for a subscription, which also determines its organization."""

    subscription_id: UUID
    provider_invoice_id: str
    #: The total in the smallest unit of the currency. Negative for a credit.
    amount: int
    #: ISO 4217 code in upper case, like `Plan.currency`.
    currency: str
    status: InvoiceStatus
    issued_at: datetime
    #: When the provider reported this state (`WebhookEvent.occurred_at`), by its clock.
    reported_at: datetime
    id: UUID = field(default_factory=uuid4)
