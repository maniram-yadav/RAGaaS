"""`StripeProvider` — `IPaymentProvider` backed by Stripe Checkout and Stripe Billing.

Self-registers under `"stripe"` in `app.core.payment_provider_factory`.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any, TypeVar
from uuid import UUID

import stripe
from pydantic import SecretStr

from app.core.payment_provider_factory import register_payment_provider
from app.core.settings import get_settings
from app.domain.billing.entities import Plan
from app.domain.billing.errors import PaymentProviderError, WebhookVerificationError
from app.domain.billing.payments import (
    CheckoutSession,
    InvoiceStatus,
    IPaymentProvider,
    ProviderInvoice,
    ProviderSubscription,
    SubscriptionStatus,
    WebhookEvent,
)

#: Seconds for one attempt. The SDK's own default is 80, and the user is waiting.
_ATTEMPT_TIMEOUT = 15.0
#: The SDK sends the same idempotency key again, so a retry can't do anything twice.
_MAX_RETRIES = 2

_SUBSCRIPTION_STATUS = {
    "incomplete": SubscriptionStatus.PENDING,
    "incomplete_expired": SubscriptionStatus.CANCELED,
    "trialing": SubscriptionStatus.TRIALING,
    "active": SubscriptionStatus.ACTIVE,
    "past_due": SubscriptionStatus.PAST_DUE,
    "unpaid": SubscriptionStatus.SUSPENDED,
    "paused": SubscriptionStatus.SUSPENDED,
    "canceled": SubscriptionStatus.CANCELED,
}

#: What reading an answer of an unexpected shape raises. The SDK doesn't validate any.
_MALFORMED = (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError)

_S = TypeVar("_S")
_T = TypeVar("_T")


class StripeProvider(IPaymentProvider):
    """Sells plans as Stripe subscriptions, through a payment page hosted by Stripe."""

    def __init__(
        self,
        secret_key: SecretStr,
        webhook_secret: SecretStr,
        http_client: stripe.HTTPClient | None = None,
    ) -> None:
        """Create the provider.

        Args:
            secret_key: Stripe API key.
            webhook_secret: Signing secret of the webhook endpoint (`whsec_...`).
            http_client: Custom HTTP client of the SDK (used by tests to stay offline).

        Raises:
            PaymentProviderError: if one of the secrets is empty. Without the second,
                anybody could sign a webhook.
        """
        if not secret_key.get_secret_value():
            raise PaymentProviderError("STRIPE_SECRET_KEY is not set")
        if not webhook_secret.get_secret_value():
            raise PaymentProviderError("STRIPE_WEBHOOK_SECRET is not set")
        self._webhook_secret = webhook_secret
        self._client = stripe.StripeClient(
            secret_key.get_secret_value(),
            max_network_retries=_MAX_RETRIES,
            http_client=http_client or stripe.HTTPXClient(timeout=_ATTEMPT_TIMEOUT),
        )

    async def create_checkout_session(
        self, *, plan: Plan, org_id: str, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        """See `IPaymentProvider`. The price is sent along, so plans needn't exist at Stripe."""
        params: stripe.checkout.SessionService.CreateParams = {
            "mode": "subscription",
            "line_items": [
                {
                    "quantity": 1,
                    "price_data": {
                        "currency": plan.currency.lower(),
                        "unit_amount": plan.price_cents,
                        "recurring": {"interval": plan.interval.value},
                        "product_data": {"name": plan.name},
                    },
                }
            ],
            # Comes back with every event about the subscription.
            "subscription_data": {"metadata": {"org_id": org_id, "plan_id": str(plan.id)}},
            "success_url": success_url,
            "cancel_url": cancel_url,
        }
        return await _request(
            lambda: self._client.checkout.sessions.create_async(params),
            lambda session: CheckoutSession(id=_text(session["id"]), url=_text(session["url"])),
        )

    async def handle_webhook(self, payload: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        """See `IPaymentProvider`. Stripe signs the time too: after 5 minutes it's refused."""
        signature = {name.lower(): value for name, value in headers.items()}.get("stripe-signature")
        if not signature or not self._is_signed(payload, signature):
            raise WebhookVerificationError("Stripe webhook refused: no valid signature")
        try:
            return _to_event(json.loads(payload))
        except _MALFORMED:
            pass
        raise PaymentProviderError("Stripe webhook failed: malformed event")

    async def cancel_subscription(self, provider_subscription_id: str) -> ProviderSubscription:
        """See `IPaymentProvider`."""
        return await _request(
            lambda: self._client.subscriptions.update_async(
                provider_subscription_id, {"cancel_at_period_end": True}
            ),
            _to_subscription,
        )

    async def get_invoice(self, provider_invoice_id: str) -> ProviderInvoice:
        """See `IPaymentProvider`."""
        return await _request(
            lambda: self._client.invoices.retrieve_async(provider_invoice_id), _to_invoice
        )

    def _is_signed(self, payload: bytes, signature: str) -> bool:
        try:
            return stripe.WebhookSignature.verify_header(
                payload.decode("utf-8"),
                signature,
                self._webhook_secret.get_secret_value(),
                stripe.Webhook.DEFAULT_TOLERANCE,
            )
        except (stripe.SignatureVerificationError, TypeError, ValueError):
            # The last two: not UTF-8, or a signature the SDK can't compare.
            return False


async def _request(send: Callable[[], Awaitable[_S]], convert: Callable[[_S], _T]) -> _T:
    """Send a request and convert the answer, converting errors to `PaymentProviderError`.

    Stripe's own message is dropped because it can quote what was sent, such as
    part of the API key. Raising outside the `except` block keeps the original
    exception out of `__context__`, so it can't reach a logged traceback either.
    """
    try:
        return convert(await send())
    except stripe.StripeError as exc:
        reason = _describe(exc)
    except _MALFORMED:
        reason = "malformed response"
    raise PaymentProviderError(f"Stripe request failed: {reason}")


def _describe(exc: stripe.StripeError) -> str:
    details = [type(exc).__name__]
    if exc.http_status:
        details.append(f"status={exc.http_status}")
    if exc.code:
        details.append(f"code={exc.code}")
    if exc.request_id:
        details.append(f"request_id={exc.request_id}")
    return " ".join(details)


# --- Stripe's objects to ours --------------------------------------------------
#
# Our requests get objects of the API version of the SDK (2024-06-20). Events have
# the version of the webhook endpoint or the account, and 2025-03-31 moved some
# fields, so those are looked up in both places.


def _to_event(event: Mapping[str, Any]) -> WebhookEvent:
    subject = event["data"]["object"]
    kind = subject["object"]
    # The preview of an invoice that doesn't exist yet (`invoice.upcoming`) has no id.
    is_invoice = kind == "invoice" and bool(subject.get("id"))
    return WebhookEvent(
        id=_text(event["id"]),
        type=_text(event["type"]),
        occurred_at=_time(event["created"]),
        subscription=_to_subscription(subject) if kind == "subscription" else None,
        invoice=_to_invoice(subject) if is_invoice else None,
    )


def _to_subscription(subscription: Mapping[str, Any]) -> ProviderSubscription:
    period_end = subscription.get("current_period_end")
    if period_end is None:
        period_end = subscription["items"]["data"][0]["current_period_end"]
    metadata = subscription.get("metadata") or {}
    return ProviderSubscription(
        id=_text(subscription["id"]),
        status=_SUBSCRIPTION_STATUS[subscription["status"]],
        current_period_end=_time(period_end),
        cancel_at_period_end=bool(subscription["cancel_at_period_end"]),
        org_id=metadata.get("org_id"),
        plan_id=_uuid(metadata.get("plan_id")),
    )


def _to_invoice(invoice: Mapping[str, Any]) -> ProviderInvoice:
    subscription = invoice.get("subscription")
    if subscription is None:
        details = (invoice.get("parent") or {}).get("subscription_details") or {}
        subscription = details.get("subscription")
    finalized_at = (invoice.get("status_transitions") or {}).get("finalized_at")
    return ProviderInvoice(
        id=_text(invoice["id"]),
        subscription_id=None if subscription is None else _text(subscription),
        amount_cents=int(invoice["total"]),
        currency=_text(invoice["currency"]).upper(),
        status=InvoiceStatus(invoice["status"]),
        issued_at=_time(finalized_at or invoice["created"]),
        url=invoice.get("hosted_invoice_url"),
    )


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError("Expected a text")
    return value


def _time(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp, UTC)


def _uuid(value: str | None) -> UUID | None:
    """`None` also for anything else, as other software can sell through the same account."""
    try:
        return UUID(value)
    except _MALFORMED:
        return None


@register_payment_provider("stripe")
def _build_stripe_provider(_payment_section: dict[str, Any]) -> IPaymentProvider:
    """Registry builder: both secrets from the env layer."""
    settings = get_settings()
    return StripeProvider(
        secret_key=settings.stripe_secret_key, webhook_secret=settings.stripe_webhook_secret
    )
