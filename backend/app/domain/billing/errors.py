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
