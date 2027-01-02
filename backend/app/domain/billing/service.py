"""`BillingService` — selling, cancelling, and storing what payment providers report."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from uuid import UUID

from app.domain.billing.errors import (
    AlreadySubscribedError,
    NotSubscribedError,
    PlanNotForSaleError,
    PlanNotFoundError,
    SeveralSubscriptionsError,
    UnknownPaymentProviderError,
    WebhookNotApplicableError,
)
from app.domain.billing.payments import (
    CheckoutSession,
    IPaymentProvider,
    ProviderInvoice,
    ProviderSubscription,
    SubscriptionStatus,
    WebhookEvent,
)
from app.domain.billing.repository import (
    IInvoiceRepository,
    IPlanRepository,
    ISubscriptionRepository,
    IWebhookEventRepository,
)
from app.domain.billing.subscriptions import Invoice, Subscription

logger = logging.getLogger(__name__)

#: The provider may still collect money for these. Not for `PENDING`: it ends by
#: itself if the first payment doesn't come, and the customer may want to try again.
_RUNNING = frozenset(
    {
        SubscriptionStatus.TRIALING,
        SubscriptionStatus.ACTIVE,
        SubscriptionStatus.PAST_DUE,
        SubscriptionStatus.SUSPENDED,
    }
)


@dataclass(frozen=True, slots=True)
class Cancellation:
    """A subscription that won't be renewed, and its state as the provider just returned it."""

    subscription_id: UUID
    state: ProviderSubscription


@dataclass(frozen=True, slots=True)
class SubscriptionOverview:
    """A subscription with what a customer wants to see about it."""

    subscription: Subscription
    #: `None` if the plan is no longer stored.
    plan_name: str | None
    #: Last issued first.
    invoices: list[Invoice]


class BillingService:
    """What the billing endpoints do, for any payment provider and database."""

    def __init__(
        self,
        *,
        plans: IPlanRepository,
        subscriptions: ISubscriptionRepository,
        invoices: IInvoiceRepository,
        webhook_events: IWebhookEventRepository,
        get_provider: Callable[[str | None], Awaitable[IPaymentProvider]],
    ) -> None:
        """Create the service.

        Args:
            plans: The plans for sale.
            subscriptions: Where subscriptions are stored.
            invoices: Where invoices are stored.
            webhook_events: Remembers the processed webhooks.
            get_provider: Returns the provider with a name, or the active one for
                `None` (`PaymentProviderFactory.get`).
        """
        self._plans = plans
        self._subscriptions = subscriptions
        self._invoices = invoices
        self._webhook_events = webhook_events
        self._get_provider = get_provider

    async def start_checkout(
        self, *, org_id: str, plan_id: UUID, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        """Open a payment page of the active provider for an organization.

        Two pages that are opened before either is paid can't be told apart here,
        so both can be paid.

        Raises:
            PlanNotFoundError: if there is no such plan.
            PlanNotForSaleError: if the plan is free.
            AlreadySubscribedError: if the organization has a running subscription.
            PaymentProviderError: if the provider fails.
        """
        plan = await self._plans.get(plan_id)
        if plan is None:
            raise PlanNotFoundError(plan_id)
        if plan.price_cents <= 0:
            raise PlanNotForSaleError
        if await self._running(org_id):
            raise AlreadySubscribedError
        provider = await self._get_provider(None)
        return await provider.create_checkout_session(
            plan=plan, org_id=org_id, success_url=success_url, cancel_url=cancel_url
        )

    async def cancel(self, *, org_id: str, subscription_id: UUID | None = None) -> Cancellation:
        """Stop the renewal of a running subscription of an organization.

        Stores nothing: the provider's answer has no time, so it couldn't be put in
        order with the webhooks. The webhook that follows is stored.

        Args:
            org_id: The organization of the user who asks for it.
            subscription_id: Which one. Only needed if there are several.

        Raises:
            NotSubscribedError: if the organization has no such running subscription.
            SeveralSubscriptionsError: if it isn't clear which one is meant.
            PaymentProviderError: if the provider fails.
        """
        running = [
            subscription
            for subscription in await self._running(org_id)
            if subscription_id in (None, subscription.id)
        ]
        if not running:
            raise NotSubscribedError
        if len(running) > 1:
            raise SeveralSubscriptionsError([subscription.id for subscription in running])
        (subscription,) = running
        # The one that sold it, which may no longer be the active one.
        provider = await self._get_provider(subscription.provider)
        state = await provider.cancel_subscription(subscription.provider_subscription_id)
        return Cancellation(subscription.id, state)

    async def list_subscriptions(self, org_id: str) -> list[SubscriptionOverview]:
        """Return all subscriptions of an organization, also those that are over.

        In the order of `ISubscriptionRepository.list_by_org`. This is what webhooks
        reported. No payment provider is asked.
        """
        subscriptions = await self._subscriptions.list_by_org(org_id)
        if not subscriptions:
            return []
        plan_names = {plan.id: plan.name for plan in await self._plans.list_all()}
        return [
            SubscriptionOverview(
                subscription=subscription,
                plan_name=plan_names.get(subscription.plan_id),
                invoices=await self._invoices.list_by_subscription(org_id, subscription.id),
            )
            for subscription in subscriptions
        ]

    async def _running(self, org_id: str) -> list[Subscription]:
        return [
            subscription
            for subscription in await self._subscriptions.list_by_org(org_id)
            if subscription.status in _RUNNING
        ]

    async def handle_webhook(
        self, provider_name: str, payload: bytes, headers: Mapping[str, str]
    ) -> None:
        """Verify a webhook and store what it reports, once.

        The event is remembered only after its state is stored. So one that fails
        midway isn't lost, but applied when it is sent again. Simultaneous
        deliveries may both get that far, which is harmless: `save` is atomic and
        doesn't change anything the second time.

        Raises:
            UnknownPaymentProviderError: if there is no such provider.
            WebhookVerificationError: if the request isn't proven to be the provider's.
            WebhookNotApplicableError: if something it refers to isn't stored (yet).
            PaymentProviderError: if the provider isn't configured or the event is malformed.
        """
        try:
            provider = await self._get_provider(provider_name)
        except ValueError as exc:
            raise UnknownPaymentProviderError from exc
        event = await provider.handle_webhook(payload, headers)
        if event.subscription is None and event.invoice is None:
            return
        if await self._webhook_events.is_processed(provider_name, event.id):
            logger.info("Webhook event %s was already processed", event.id)
            return
        if event.subscription is not None:
            await self._store_subscription(provider_name, event, event.subscription)
        if event.invoice is not None:
            await self._store_invoice(provider_name, event, event.invoice)
        await self._webhook_events.mark_processed(provider_name, event.id)

    async def _store_subscription(
        self, provider_name: str, event: WebhookEvent, reported: ProviderSubscription
    ) -> None:
        org_id, plan_id = reported.org_id, reported.plan_id
        if not org_id or plan_id is None:
            # Not sold here, unless the data was removed at the provider later.
            known = await self._subscriptions.get_by_provider_id(provider_name, reported.id)
            if known is None:
                logger.info("Webhook event %s is about a sale of other software", event.id)
                return
            org_id, plan_id = known.org_id, known.plan_id
        if await self._plans.get(plan_id) is None:
            # Somebody pays for it, so it mustn't be dropped silently.
            raise WebhookNotApplicableError(f"Event {event.id}: plan {plan_id} isn't stored")
        await self._subscriptions.save(
            Subscription(
                org_id=org_id,
                plan_id=plan_id,
                provider=provider_name,
                provider_subscription_id=reported.id,
                status=reported.status,
                current_period_end=reported.current_period_end,
                reported_at=event.occurred_at,
            )
        )

    async def _store_invoice(
        self, provider_name: str, event: WebhookEvent, reported: ProviderInvoice
    ) -> None:
        if reported.subscription_id is None:
            return
        subscription = await self._subscriptions.get_by_provider_id(
            provider_name, reported.subscription_id
        )
        if subscription is None:
            raise WebhookNotApplicableError(
                f"Event {event.id}: subscription {reported.subscription_id} isn't stored yet"
            )
        await self._invoices.save(
            subscription.org_id,
            Invoice(
                subscription_id=subscription.id,
                provider_invoice_id=reported.id,
                amount=reported.amount_cents,
                currency=reported.currency,
                status=reported.status,
                issued_at=reported.issued_at,
                reported_at=event.occurred_at,
            ),
        )
