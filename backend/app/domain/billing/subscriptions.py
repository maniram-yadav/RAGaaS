"""`Subscription` and `Invoice`: what is stored about a sale (plan §4.8, §6).

Both are copies of what a payment provider reports. `app.domain.billing.payments`
has the reports themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

from app.domain.billing.payments import InvoiceStatus, SubscriptionStatus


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
