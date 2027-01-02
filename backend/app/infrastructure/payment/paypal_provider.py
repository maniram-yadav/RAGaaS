"""`PayPalProvider` — `IPaymentProvider` backed by PayPal Subscriptions.

Self-registers under `"paypal"` in `app.core.payment_provider_factory`.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from uuid import uuid4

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

_LIVE_URL = "https://api-m.paypal.com"
_SANDBOX_URL = "https://api-m.sandbox.paypal.com"

_INTERVAL_UNIT = {PlanInterval.MONTH: "MONTH", PlanInterval.YEAR: "YEAR"}

#: After so many failed payments in a row, PayPal suspends the subscription.
_MAX_FAILED_PAYMENTS = 3

#: Of PayPal's currencies, only the yen has no smaller unit. All others have hundredths.
_WITHOUT_HUNDREDTHS = frozenset({"JPY"})

#: The header with each field of the request that verifies a webhook.
_SIGNATURE_HEADERS = {
    "auth_algo": "paypal-auth-algo",
    "cert_url": "paypal-cert-url",
    "transmission_id": "paypal-transmission-id",
    "transmission_sig": "paypal-transmission-sig",
    "transmission_time": "paypal-transmission-time",
}

_SUBSCRIPTION_STATUS = {
    "APPROVAL_PENDING": SubscriptionStatus.PENDING,
    "APPROVED": SubscriptionStatus.PENDING,
    "ACTIVE": SubscriptionStatus.ACTIVE,
    "SUSPENDED": SubscriptionStatus.SUSPENDED,
    "CANCELLED": SubscriptionStatus.CANCELED,
    "EXPIRED": SubscriptionStatus.CANCELED,
}

#: A refund doesn't change that it was paid, like with other providers' invoices.
_SALE_STATUS = {
    "pending": InvoiceStatus.OPEN,
    "completed": InvoiceStatus.PAID,
    "partially_refunded": InvoiceStatus.PAID,
    "refunded": InvoiceStatus.PAID,
    "denied": InvoiceStatus.UNCOLLECTIBLE,
}


class PayPalProvider(IPaymentProvider):
    """Sells plans as PayPal subscriptions, which the customer approves at PayPal.

    PayPal makes no invoices for them, so each payment ("sale") is reported as one.
    """

    def __init__(
        self,
        client_id: str,
        client_secret: SecretStr,
        webhook_id: str,
        sandbox: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create the provider.

        Args:
            client_id: Id of the REST app at PayPal.
            client_secret: Secret of the app.
            webhook_id: The id PayPal gave the webhook. It isn't secret, but proves that
                an event was sent to this webhook and not to somebody else's.
            sandbox: Whether the app belongs to PayPal's test environment.
            transport: Custom HTTP transport (used by tests to stay offline).

        Raises:
            PaymentProviderError: if one of the first three is empty.
        """
        for name, value in (
            ("PAYPAL_CLIENT_ID", client_id),
            ("PAYPAL_CLIENT_SECRET", client_secret.get_secret_value()),
            ("PAYPAL_WEBHOOK_ID", webhook_id),
        ):
            if not value:
                raise PaymentProviderError(f"{name} is not set")
        self._auth = httpx.BasicAuth(client_id, client_secret.get_secret_value())
        self._webhook_id = webhook_id
        self._api = HttpApi(
            "PayPal",
            _SANDBOX_URL if sandbox else _LIVE_URL,
            # The token endpoint has another format.
            lambda body: body.get("name") or body["error"],
            transport=transport,
        )
        self._token = ""
        self._token_expires = 0.0

    async def create_checkout_session(
        self, *, plan: Plan, org_id: str, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        """See `IPaymentProvider`. The price is sent along, so plans needn't exist at PayPal."""
        product_id = await self._create(
            "/v1/catalogs/products", {"name": plan.name, "type": "DIGITAL"}
        )
        price = {
            "value": _to_value(plan.price_cents, plan.currency),
            "currency_code": plan.currency,
        }
        plan_id = await self._create(
            "/v1/billing/plans",
            {
                "product_id": product_id,
                "name": plan.name,
                "billing_cycles": [
                    {
                        "frequency": {
                            "interval_unit": _INTERVAL_UNIT[plan.interval],
                            "interval_count": 1,
                        },
                        "tenure_type": "REGULAR",
                        "sequence": 1,
                        "total_cycles": 0,  # Until it is cancelled.
                        "pricing_scheme": {"fixed_price": price},
                    }
                ],
                "payment_preferences": {
                    "auto_bill_outstanding": True,
                    "payment_failure_threshold": _MAX_FAILED_PAYMENTS,
                },
            },
        )
        return await self._api.request(
            "POST",
            "/v1/billing/subscriptions",
            _to_checkout_session,
            headers=await self._headers_to_create(),
            json={
                "plan_id": plan_id,
                # PayPal's only field for our data. It allows 127 characters.
                "custom_id": f"{plan.id}:{org_id}",
                "application_context": {
                    "user_action": "SUBSCRIBE_NOW",
                    "shipping_preference": "NO_SHIPPING",
                    # No payments that take days to arrive.
                    "payment_method": {"payee_preferred": "IMMEDIATE_PAYMENT_REQUIRED"},
                    "return_url": success_url,
                    "cancel_url": cancel_url,
                },
            },
        )

    async def handle_webhook(self, payload: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        """See `IPaymentProvider`. Asks PayPal whether the event is genuine.

        Then asks for the subscription, also for an event about a payment: a successful
        renewal has no event of its own about the subscription, whose period it changes.
        The state can be newer than `occurred_at`. That is harmless, because whatever
        changed it has a later event.
        """
        await self._verify(payload, headers)
        event, subscription_id = _read_event(payload)
        if subscription_id is None:
            return event
        return replace(event, subscription=await self._get_subscription(subscription_id))

    async def cancel_subscription(self, provider_subscription_id: str) -> ProviderSubscription:
        """See `IPaymentProvider`, but **it ends at once**, also if more is already paid.

        PayPal can't cancel for the end of the period.
        """
        try:
            await self._api.request(
                "POST",
                f"{_subscription_path(provider_subscription_id)}/cancel",
                lambda _nothing: None,
                headers=await self._headers(),
                json={"reason": "Cancelled by the customer"},
            )
        except RequestRefusedError:
            # It can be over already, maybe by an earlier attempt that got no answer.
            subscription = await self._get_subscription(provider_subscription_id)
            if subscription.status is not SubscriptionStatus.CANCELED:
                raise
            return subscription
        return await self._get_subscription(provider_subscription_id)

    async def get_invoice(self, provider_invoice_id: str) -> ProviderInvoice:
        """See `IPaymentProvider`. The id is the one of a payment."""
        return await self._api.request(
            "GET",
            f"/v1/payments/sale/{quote(provider_invoice_id, safe='')}",
            _to_invoice,
            headers=await self._headers(),
        )

    async def _get_subscription(self, subscription_id: str) -> ProviderSubscription:
        return await self._api.request(
            "GET",
            _subscription_path(subscription_id),
            _to_subscription,
            headers=await self._headers(),
        )

    async def _create(self, path: str, body: dict[str, Any]) -> str:
        return await self._api.request(
            "POST",
            path,
            lambda created: text(created["id"]),
            headers=await self._headers_to_create(),
            json=body,
        )

    async def _headers_to_create(self) -> dict[str, str]:
        """With an id that stays the same in every attempt, so that nothing is made twice."""
        return {**await self._headers(), "PayPal-Request-Id": str(uuid4())}

    async def _headers(self) -> dict[str, str]:
        if time.monotonic() >= self._token_expires:
            self._token, lifetime = await self._api.request(
                "POST",
                "/v1/oauth2/token",
                lambda answer: (text(answer["access_token"]), int(answer["expires_in"])),
                auth=self._auth,
                data={"grant_type": "client_credentials"},
            )
            # A minute earlier, so that it doesn't expire on the way.
            self._token_expires = time.monotonic() + lifetime - 60
        return {"Authorization": f"Bearer {self._token}"}

    async def _verify(self, payload: bytes, headers: Mapping[str, str]) -> None:
        """Let PayPal check the signature.

        Raises:
            WebhookVerificationError: if it isn't PayPal's.
        """
        by_name = {name.lower(): value for name, value in headers.items()}
        fields = {field: by_name.get(name) for field, name in _SIGNATURE_HEADERS.items()}
        if all(fields.values()) and _is_json_object(payload):
            start = json.dumps({**fields, "webhook_id": self._webhook_id})[:-1]
            try:
                verified = await self._api.request(
                    "POST",
                    "/v1/notifications/verify-webhook-signature",
                    lambda answer: answer["verification_status"] == "SUCCESS",
                    headers={**await self._headers(), "Content-Type": "application/json"},
                    # The event exactly as received: parsed and serialized again, it can fail.
                    content=start.encode() + b', "webhook_event": ' + payload + b"}",
                )
            except RequestRefusedError as exc:
                if exc.status not in (400, 422):
                    raise
                # PayPal doesn't even accept the form of the headers.
                verified = False
            if verified:
                return
        raise WebhookVerificationError("PayPal webhook refused: no valid signature")


def _is_json_object(payload: bytes) -> bool:
    """Whether it can be put into another JSON object without changing the rest of that."""
    try:
        return isinstance(json.loads(payload.decode("utf-8")), dict)
    except (ValueError, RecursionError):
        return False


def _subscription_path(subscription_id: str) -> str:
    return f"/v1/billing/subscriptions/{quote(subscription_id, safe='')}"


# --- PayPal's objects to ours --------------------------------------------------


def _read_event(payload: bytes) -> tuple[WebhookEvent, str | None]:
    """A verified event, still without its subscription, and the id of that if it has one."""
    try:
        event = json.loads(payload)
        kind, resource = event.get("resource_type"), event.get("resource")
        invoice = _to_invoice(resource) if kind == "sale" else None
        subscription_id = invoice.subscription_id if invoice else None
        if kind == "subscription":
            subscription_id = text(resource["id"])
        return (
            WebhookEvent(
                id=text(event["id"]),
                type=text(event["event_type"]),
                occurred_at=_time(event["create_time"]),
                invoice=invoice,
            ),
            subscription_id,
        )
    except MALFORMED:
        pass
    raise PaymentProviderError("PayPal webhook failed: malformed event")


def _to_checkout_session(subscription: Mapping[str, Any]) -> CheckoutSession:
    [url] = [link["href"] for link in subscription["links"] if link["rel"] == "approve"]
    return CheckoutSession(id=text(subscription["id"]), url=text(url))


def _to_subscription(subscription: Mapping[str, Any]) -> ProviderSubscription:
    billing = subscription.get("billing_info") or {}
    status = _SUBSCRIPTION_STATUS[subscription["status"]]
    if status is SubscriptionStatus.ACTIVE and billing.get("failed_payments_count"):
        # PayPal calls it active until it gives up, even if nothing was ever paid.
        paid_before = billing.get("last_payment") is not None
        status = SubscriptionStatus.PAST_DUE if paid_before else SubscriptionStatus.PENDING
    period_end = billing.get("next_billing_time")
    plan_id, _, org_id = (subscription.get("custom_id") or "").partition(":")
    sold_plan = plan_uuid(plan_id)
    return ProviderSubscription(
        id=text(subscription["id"]),
        status=status,
        current_period_end=None if period_end is None else _time(period_end),
        cancel_at_period_end=False,  # There is no such thing.
        # Other software can use the field for anything.
        org_id=(org_id or None) if sold_plan else None,
        plan_id=sold_plan if org_id else None,
    )


def _to_invoice(sale: Mapping[str, Any]) -> ProviderInvoice:
    subscription_id = sale.get("billing_agreement_id")
    currency = text(sale["amount"]["currency"]).upper()
    return ProviderInvoice(
        id=text(sale["id"]),
        subscription_id=None if subscription_id is None else text(subscription_id),
        amount_cents=_from_value(sale["amount"]["total"], currency),
        currency=currency,
        status=_SALE_STATUS[sale["state"]],
        issued_at=_time(sale["create_time"]),
        url=None,
    )


def _to_value(amount: int, currency: str) -> str:
    """An amount like PayPal wants it: `2900` cents are `29.00`.

    Without `.00` in whole amounts, because it refuses decimals for some currencies.
    """
    if currency in _WITHOUT_HUNDREDTHS:
        return str(amount)
    whole, hundredths = divmod(amount, 100)
    return f"{whole}.{hundredths:02}" if hundredths else str(whole)


def _from_value(value: str, currency: str) -> int:
    amount = Decimal(text(value))
    if currency not in _WITHOUT_HUNDREDTHS:
        amount *= 100
    if amount != int(amount):
        raise ValueError("Not a whole number of the smallest unit")
    return int(amount)


def _time(value: str) -> datetime:
    time_ = datetime.fromisoformat(value)
    if time_.tzinfo is None:
        raise ValueError("Time without a zone")
    return time_


@register_payment_provider("paypal")
def _build_paypal_provider(_payment_section: dict[str, Any]) -> IPaymentProvider:
    """Registry builder: the credentials from the env layer."""
    settings = get_settings()
    return PayPalProvider(
        client_id=settings.paypal_client_id,
        client_secret=settings.paypal_client_secret,
        webhook_id=settings.paypal_webhook_id,
        sandbox=settings.paypal_sandbox,
    )
