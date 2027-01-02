"""Domain-level errors for the billing module."""

from __future__ import annotations

from uuid import UUID


class PaymentProviderError(Exception):
    """Raised when an `IPaymentProvider` is misconfigured or a request to it fails.

    The message is safe to log or store: implementations must never include
    credentials, customer data or raw vendor error text.
    """


class WebhookVerificationError(PaymentProviderError):
    """Raised when a webhook isn't proven to come from the provider. Nothing in it is to be used."""


class SubscriptionNotFoundError(Exception):
    """The subscription doesn't exist, or belongs to another organization.

    The two are deliberately indistinguishable, so that ids can't be probed.
    """

    def __init__(self, subscription_id: UUID) -> None:
        self.subscription_id = subscription_id
        super().__init__(f"No subscription found with id {subscription_id!s}")


class SubscriptionOwnerError(Exception):
    """A subscription of the provider is already stored for another organization."""

    def __init__(self, provider: str, provider_subscription_id: str) -> None:
        self.provider = provider
        self.provider_subscription_id = provider_subscription_id
        super().__init__(
            f"Subscription {provider_subscription_id!r} of {provider!r} "
            "belongs to another organization"
        )


class InvoiceNotFoundError(Exception):
    """The invoice doesn't exist, or belongs to another organization."""

    def __init__(self, invoice_id: UUID) -> None:
        self.invoice_id = invoice_id
        super().__init__(f"No invoice found with id {invoice_id!s}")


class PlanNotFoundError(Exception):
    """No plan is stored with this id."""

    def __init__(self, plan_id: UUID) -> None:
        self.plan_id = plan_id
        super().__init__(f"No plan found with id {plan_id!s}")


class PlanNotForSaleError(Exception):
    """The plan costs nothing, so there is nothing to pay for."""


class AlreadySubscribedError(Exception):
    """The organization has a subscription that isn't over, and a second one would be paid too."""


class NotSubscribedError(Exception):
    """The organization has no running subscription, or not the one asked for.

    Deliberately the same for one that is over, one of another organization and
    one that doesn't exist, so that ids can't be probed.
    """


class SeveralSubscriptionsError(Exception):
    """The organization has several running subscriptions, so it has to be said which one."""

    def __init__(self, subscription_ids: list[UUID]) -> None:
        self.subscription_ids = subscription_ids
        super().__init__(f"{len(subscription_ids)} running subscriptions")


class UnknownPaymentProviderError(Exception):
    """There is no payment provider with this name."""


class WebhookNotApplicableError(Exception):
    """A genuine event can't be stored yet, so the provider has to send it again."""


class QuotaExceededError(Exception):
    """The organization's plan doesn't allow this now.

    The message is for the user, and says what they can do.
    """


class QuotaCheckError(Exception):
    """It can't be determined whether a quota is used up. The message is safe to log."""
