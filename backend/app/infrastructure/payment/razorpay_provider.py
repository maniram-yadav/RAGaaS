"""`RazorpayProvider` — `IPaymentProvider` backed by Razorpay Subscriptions.

Self-registers under `"razorpay"` in `app.core.payment_provider_factory`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.core.payment_provider_factory import register_payment_provider
from app.core.settings import get_settings
from app.domain.billing.entities import Plan, PlanInterval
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
from app.infrastructure.payment.http_api import (
    MALFORMED,
    HttpApi,
    RequestRefusedError,
    plan_uuid,
    text,
)

_BASE_URL = "https://api.razorpay.com"

_PERIOD = {PlanInterval.MONTH: "monthly", PlanInterval.YEAR: "yearly"}
#: Razorpay has no subscriptions without an end. This is ten years. It allows more, but
#: not every bank's mandate does.
_TOTAL_COUNT = {PlanInterval.MONTH: 120, PlanInterval.YEAR: 10}

#: Seconds in which a payment page can be used, as long as Stripe's. The default is 30 years.
_CHECKOUT_LIFETIME = 24 * 3600

_SUBSCRIPTION_STATUS = {
    "created": SubscriptionStatus.PENDING,
    # The customer agreed to the payments, and the first one is still to come.
    "authenticated": SubscriptionStatus.PENDING,
    "active": SubscriptionStatus.ACTIVE,
    "pending": SubscriptionStatus.PAST_DUE,
    "halted": SubscriptionStatus.SUSPENDED,
    "paused": SubscriptionStatus.SUSPENDED,
    "cancelled": SubscriptionStatus.CANCELED,
    "completed": SubscriptionStatus.CANCELED,
    "expired": SubscriptionStatus.CANCELED,
}

_INVOICE_STATUS = {
    "draft": InvoiceStatus.DRAFT,
    "issued": InvoiceStatus.OPEN,
    "partially_paid": InvoiceStatus.OPEN,
    "paid": InvoiceStatus.PAID,
    "cancelled": InvoiceStatus.VOID,
    "expired": InvoiceStatus.VOID,
    "deleted": InvoiceStatus.VOID,
}


class RazorpayProvider(IPaymentProvider):
    """Sells plans as Razorpay subscriptions, through a payment page hosted by Razorpay."""

    def __init__(
        self,
        key_id: str,
        key_secret: SecretStr,
        webhook_secret: SecretStr,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create the provider.

        Args:
            key_id: Id of the API key (`rzp_...`).
            key_secret: Secret of the API key.
            webhook_secret: The secret entered for the webhook at Razorpay.
            transport: Custom HTTP transport (used by tests to stay offline).

        Raises:
            PaymentProviderError: if one of them is empty. Without the last, anybody
                could sign a webhook.
        """
        for name, value in (
            ("RAZORPAY_KEY_ID", key_id),
            ("RAZORPAY_KEY_SECRET", key_secret.get_secret_value()),
            ("RAZORPAY_WEBHOOK_SECRET", webhook_secret.get_secret_value()),
        ):
            if not value:
                raise PaymentProviderError(f"{name} is not set")
        self._auth = httpx.BasicAuth(key_id, key_secret.get_secret_value())
        self._webhook_secret = webhook_secret
        self._api = HttpApi(
            "Razorpay", _BASE_URL, lambda body: body["error"]["code"], transport=transport
        )

    async def create_checkout_session(
        self, *, plan: Plan, org_id: str, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        """See `IPaymentProvider`, but **the customer isn't sent back**.

        Razorpay's page for subscriptions takes no return URL, so `success_url` and
        `cancel_url` are unused. The price is sent along, so plans needn't exist there.
        """
        plan_id = await self._api.request(
            "POST",
            "/v1/plans",
            lambda created: text(created["id"]),
            auth=self._auth,
            json={
                "period": _PERIOD[plan.interval],
                "interval": 1,
                "item": {
                    "name": plan.name,
                    "amount": plan.price_cents,
                    "currency": plan.currency,
                },
            },
        )
        return await self._api.request(
            "POST",
            "/v1/subscriptions",
            lambda created: CheckoutSession(text(created["id"]), text(created["short_url"])),
            auth=self._auth,
            json={
                "plan_id": plan_id,
                "total_count": _TOTAL_COUNT[plan.interval],
                "expire_by": int(time.time()) + _CHECKOUT_LIFETIME,
                # Comes back with every event about the subscription.
                "notes": {"org_id": org_id, "plan_id": str(plan.id)},
            },
        )

    async def handle_webhook(self, payload: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        """See `IPaymentProvider`.

        The signature covers neither the time nor the event's id, which is in a header.
        So an old request can be repeated under another id. It still has its old time,
        which keeps it from replacing anything newer.
        """
        by_name = {name.lower(): value for name, value in headers.items()}
        expected = hmac.new(
            self._webhook_secret.get_secret_value().encode(), payload, hashlib.sha256
        ).hexdigest()
        signature = by_name.get("x-razorpay-signature", "")
        if not hmac.compare_digest(signature.encode(), expected.encode()):
            raise WebhookVerificationError("Razorpay webhook refused: no valid signature")
        try:
            return _to_event(by_name.get("x-razorpay-event-id"), json.loads(payload))
        except MALFORMED:
            pass
        raise PaymentProviderError("Razorpay webhook failed: malformed event")

    async def cancel_subscription(self, provider_subscription_id: str) -> ProviderSubscription:
        """See `IPaymentProvider`.

        One that isn't paid now ends at once, as Razorpay can only wait for the end of a
        running period.
        """
        path = f"/v1/subscriptions/{quote(provider_subscription_id, safe='')}"
        before = await self._api.request("GET", path, _to_subscription, auth=self._auth)
        if before.status is SubscriptionStatus.CANCELED or before.cancel_at_period_end:
            return before
        paid = before.status is SubscriptionStatus.ACTIVE
        try:
            after = await self._api.request(
                "POST",
                f"{path}/cancel",
                _to_subscription,
                auth=self._auth,
                json={"cancel_at_cycle_end": paid},
            )
        except RequestRefusedError:
            # Also if it ended meanwhile, or an earlier attempt worked without an answer.
            after = await self._api.request("GET", path, _to_subscription, auth=self._auth)
            if after.status is not SubscriptionStatus.CANCELED:
                raise
        # Razorpay's object doesn't show it, but it accepted just that.
        running = after.status is not SubscriptionStatus.CANCELED
        return replace(after, cancel_at_period_end=running)

    async def get_invoice(self, provider_invoice_id: str) -> ProviderInvoice:
        """See `IPaymentProvider`."""
        return await self._api.request(
            "GET",
            f"/v1/invoices/{quote(provider_invoice_id, safe='')}",
            _to_invoice,
            auth=self._auth,
        )


# --- Razorpay's objects to ours ------------------------------------------------


def _to_event(event_id: object, event: Mapping[str, Any]) -> WebhookEvent:
    payload = event["payload"]
    subscription = payload.get("subscription")
    invoice = payload.get("invoice")
    payment = payload.get("payment")
    reported = None
    if invoice is not None:
        reported = _to_invoice(invoice["entity"])
    elif subscription is not None and payment is not None:
        reported = _to_paid_invoice(payment["entity"], text(subscription["entity"]["id"]))
    return WebhookEvent(
        id=text(event_id),
        type=text(event["event"]),
        # One of the documented samples has the time inside of `payload`.
        occurred_at=_time(event.get("created_at") or payload["created_at"]),
        subscription=None if subscription is None else _to_subscription(subscription["entity"]),
        invoice=reported,
    )


def _to_subscription(subscription: Mapping[str, Any]) -> ProviderSubscription:
    status = _SUBSCRIPTION_STATUS[subscription["status"]]
    period_end = subscription.get("current_end")
    # An empty object is sent as a list.
    notes = subscription.get("notes") or {}
    return ProviderSubscription(
        id=text(subscription["id"]),
        status=status,
        current_period_end=None if period_end is None else _time(period_end),
        # Only known for the last period. A cancellation that is still to come isn't shown.
        cancel_at_period_end=(
            status is SubscriptionStatus.ACTIVE and subscription.get("remaining_count") == 0
        ),
        org_id=notes.get("org_id"),
        plan_id=plan_uuid(notes.get("plan_id")),
    )


def _to_invoice(invoice: Mapping[str, Any]) -> ProviderInvoice:
    subscription_id = invoice.get("subscription_id")
    return ProviderInvoice(
        id=text(invoice["id"]),
        subscription_id=None if subscription_id is None else text(subscription_id),
        amount_cents=int(invoice["amount"]),
        currency=text(invoice["currency"]).upper(),
        status=_INVOICE_STATUS[invoice["status"]],
        issued_at=_time(invoice.get("issued_at") or invoice["created_at"]),
        url=invoice.get("short_url"),
    )


def _to_paid_invoice(payment: Mapping[str, Any], subscription_id: str) -> ProviderInvoice | None:
    """The invoice of a successful payment for a subscription.

    Subscriptions' events have the payment instead of the invoice, and Razorpay doesn't
    say whether there are events about subscriptions' invoices as well.
    """
    if payment["status"] != "captured" or not payment.get("invoice_id"):
        return None
    return ProviderInvoice(
        id=text(payment["invoice_id"]),
        subscription_id=subscription_id,
        amount_cents=int(payment["amount"]),
        currency=text(payment["currency"]).upper(),
        status=InvoiceStatus.PAID,
        issued_at=_time(payment["created_at"]),
        url=None,
    )


def _time(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp, UTC)


@register_payment_provider("razorpay")
def _build_razorpay_provider(_payment_section: dict[str, Any]) -> IPaymentProvider:
    """Registry builder: the credentials from the env layer."""
    settings = get_settings()
    return RazorpayProvider(
        key_id=settings.razorpay_key_id,
        key_secret=settings.razorpay_key_secret,
        webhook_secret=settings.razorpay_webhook_secret,
    )
