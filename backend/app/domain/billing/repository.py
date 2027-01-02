"""Where plans, subscriptions and invoices are kept."""

from __future__ import annotations

from abc import ABC, abstractmethod
from uuid import UUID

from app.domain.billing.entities import Plan
from app.domain.billing.subscriptions import Invoice, Subscription


class IPlanRepository(ABC):
    """Persistence contract for `Plan`. Not scoped by organization: plans are public."""

    @abstractmethod
    async def list_all(self) -> list[Plan]:
        """Return every plan, cheapest first, and those with the same price by id."""

    @abstractmethod
    async def get(self, plan_id: UUID) -> Plan | None:
        """Return a plan, or `None` if there is none with this id."""

    @abstractmethod
    async def add_if_missing(self, plan: Plan) -> bool:
        """Store `plan`, unless there is one with its id, which stays as it is.

        Returns:
            Whether the plan was stored.
        """


class ISubscriptionRepository(ABC):
    """Persistence contract for `Subscription`.

    There is one record per subscription of a provider, identified by `provider`
    and `provider_subscription_id`. An organization can have several.
    """

    @abstractmethod
    async def save(self, subscription: Subscription) -> Subscription:
        """Store the state of a subscription, unless a newer one is stored.

        Creates the record if the provider's subscription is unknown. Otherwise
        replaces `plan_id`, `status`, `current_period_end` and `reported_at`, if
        `reported_at` isn't before the stored one. This is atomic, so reports can
        come twice, at once and in any order. Of different reports with the same
        `reported_at`, the one with the more advanced status stays (see
        `replaceable_statuses`), and if that is equal too, the one saved last.

        Returns:
            What is stored now. Its `id` is the one of the first save, and its
            state is another one than given if that was outdated.

        Raises:
            SubscriptionOwnerError: if it is stored for another organization.
        """

    @abstractmethod
    async def get(self, org_id: str, subscription_id: UUID) -> Subscription | None:
        """Return a subscription, or `None` if the organization has none with this id."""

    @abstractmethod
    async def get_by_provider_id(
        self, provider: str, provider_subscription_id: str
    ) -> Subscription | None:
        """Return the subscription of **any** organization with the provider's id.

        Only for reports of the provider, such as verified webhooks, which don't
        say whose subscription it is. Never use it for what a user asks for.
        """

    @abstractmethod
    async def list_by_org(self, org_id: str) -> list[Subscription]:
        """Return all subscriptions of an organization, also those that are over.

        The one with the latest `reported_at` comes first, then by id.
        """

    @abstractmethod
    async def delete(self, org_id: str, subscription_id: UUID) -> None:
        """Delete a subscription with its invoices. One that ended is normally kept.

        Raises:
            SubscriptionNotFoundError: if the organization has none with this id.
        """


class IWebhookEventRepository(ABC):
    """Remembers which events of payment providers were processed.

    Not scoped by organization: it only has the providers' event ids.
    """

    @abstractmethod
    async def is_processed(self, provider: str, event_id: str) -> bool:
        """Return whether `mark_processed` was called for the event."""

    @abstractmethod
    async def mark_processed(self, provider: str, event_id: str) -> None:
        """Remember the event. To be called only after all its changes are stored:
        an event that is remembered is never processed again. Doing it twice is no error.
        """


class IInvoiceRepository(ABC):
    """Persistence contract for `Invoice`.

    There is one record per subscription and `provider_invoice_id`. An invoice
    belongs to the organization of its subscription, which every method checks.
    """

    @abstractmethod
    async def save(self, org_id: str, invoice: Invoice) -> Invoice:
        """Store the state of an invoice, unless a newer one is stored.

        Works like `ISubscriptionRepository.save`, and replaces everything but
        the ids.

        Raises:
            SubscriptionNotFoundError: if the organization doesn't have the subscription.
        """

    @abstractmethod
    async def get(self, org_id: str, invoice_id: UUID) -> Invoice | None:
        """Return an invoice, or `None` if the organization has none with this id."""

    @abstractmethod
    async def list_by_subscription(self, org_id: str, subscription_id: UUID) -> list[Invoice]:
        """Return the invoices of a subscription, last issued first, then by id.

        Empty if the organization doesn't have the subscription.
        """

    @abstractmethod
    async def delete(self, org_id: str, invoice_id: UUID) -> None:
        """Delete an invoice.

        Raises:
            InvoiceNotFoundError: if the organization has none with this id.
        """
