"""Domain-level errors for the billing module."""

from __future__ import annotations


class PaymentProviderError(Exception):
    """Raised when an `IPaymentProvider` is misconfigured or a request to it fails.

    The message is safe to log or store: implementations must never include
    credentials, customer data or raw vendor error text.
    """


class WebhookVerificationError(PaymentProviderError):
    """Raised when a webhook isn't proven to come from the provider. Nothing in it is to be used."""
