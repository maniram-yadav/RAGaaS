"""`IPaymentProvider` — the abstraction for selling subscriptions (plan §4.8).

Everything here is independent of the provider. Concrete implementations live in
`app.infrastructure.payment` and are resolved via
`app.core.payment_provider_factory.PaymentProviderFactory`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from uuid import UUID

from app.domain.billing.entities import Plan


class SubscriptionStatus(str, Enum):
    """The state of a subscription, whatever the provider calls it."""

    #: Waiting for the first payment.
    PENDING = "pending"
    TRIALING = "trialing"
    ACTIVE = "active"
    #: A renewal payment failed, and the provider is still trying to collect it.
    PAST_DUE = "past_due"
    #: Not being paid, but it can be resumed.
    SUSPENDED = "suspended"
    #: Over for good, also if the first payment never came.
    CANCELED = "canceled"


class InvoiceStatus(str, Enum):
    """The state of an invoice, whatever the provider calls it."""

    DRAFT = "draft"
    OPEN = "open"
    PAID = "paid"
    UNCOLLECTIBLE = "uncollectible"
    VOID = "void"


@dataclass(frozen=True, slots=True)
class CheckoutSession:
    """A payment page of the provider, to which the customer is to be redirected."""

    id: str
    url: str


@dataclass(frozen=True, slots=True)
class ProviderSubscription:
    """A subscription as the provider reports it."""

    #: The provider's id.
    id: str
    status: SubscriptionStatus
    #: Until when it is paid. `None` if the provider gives no date.
    current_period_end: datetime | None
    #: Whether it ends then instead of being renewed.
    cancel_at_period_end: bool
    #: What was passed to `create_checkout_session`. `None` if the subscription wasn't made by it.
    org_id: str | None
    plan_id: UUID | None


@dataclass(frozen=True, slots=True)
class ProviderInvoice:
    """An invoice as the provider reports it."""

    #: The provider's id.
    id: str
    #: The provider's id of the subscription. `None` if the invoice is for something else.
    subscription_id: str | None
    #: The total in the smallest unit of the currency. Negative for a credit.
    amount_cents: int
    #: ISO 4217 code in upper case, like `Plan.currency`.
    currency: str
    status: InvoiceStatus
    issued_at: datetime
    #: Where the customer can see and pay it, if there is such a page.
    url: str | None


@dataclass(frozen=True, slots=True)
class WebhookEvent:
    """A verified event. It has the new state of what it is about, not only the change.

    An event about anything but a subscription or an invoice has neither, and can
    be acknowledged and ignored.
    """

    #: The provider's id, which stays the same if the event is delivered again.
    id: str
    #: The provider's name for it. Only meant for logs.
    type: str
    #: Providers don't guarantee the order of delivery, so an older event can come later.
    occurred_at: datetime
    subscription: ProviderSubscription | None = None
    invoice: ProviderInvoice | None = None


class IPaymentProvider(ABC):
    """Strategy interface for a payment provider.

    Every method raises `PaymentProviderError` if the request fails or the answer
    can't be understood. Exceptions of a vendor's SDK never escape.
    """

    @abstractmethod
    async def create_checkout_session(
        self, *, plan: Plan, org_id: str, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        """Start the purchase of a subscription to `plan` for an organization.

        Nothing is sold yet: `handle_webhook` reports the subscription, with the
        `org_id` and the id of the plan.

        Args:
            plan: What to subscribe to. Its price is taken from here.
            org_id: The organization that will own the subscription.
            success_url: Where the customer goes after paying. Being there proves nothing.
            cancel_url: Where the customer goes after giving up.
        """

    @abstractmethod
    async def handle_webhook(self, payload: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        """Verify a webhook request and return what it reports. Changes nothing.

        An event that is delivered twice is returned twice, so the caller has to
        remember the ids.

        Args:
            payload: The body exactly as received. Parsed and serialized again, it fails.
            headers: All headers of the request, in any case.

        Raises:
            WebhookVerificationError: if the request isn't proven to be the provider's.
        """

    @abstractmethod
    async def cancel_subscription(self, provider_subscription_id: str) -> ProviderSubscription:
        """Stop a subscription from being renewed, and return its new state.

        The customer keeps what is already paid: the subscription normally stays
        as it is until `current_period_end`. Doing this twice is no error.
        """

    @abstractmethod
    async def get_invoice(self, provider_invoice_id: str) -> ProviderInvoice:
        """Return the current state of an invoice."""
