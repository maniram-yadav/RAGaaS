"""The payment providers the `IPaymentProvider` contract runs against, each over a fake of its API.

The HTTP transport is mocked, so the real providers (and the `stripe` SDK) run without
any network access. The fakes keep state, so a test can buy, pay and cancel. They follow
the vendors' documentation, not observed behavior. Another provider is one more
`FakePaymentApi` here and one more subclass of the contract.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import zlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl
from uuid import uuid4

import httpx
import stripe
from pydantic import SecretStr

from app.domain.billing import IPaymentProvider
from app.infrastructure.payment.paypal_provider import PayPalProvider
from app.infrastructure.payment.razorpay_provider import RazorpayProvider
from app.infrastructure.payment.stripe_provider import StripeProvider

#: Quoted by every error of a fake API, as real ones can quote what was sent.
SECRET = "very-secret-key"
WEBHOOK_SECRET = "very-secret-webhook-key"
NOW = int(time.time())
MONTH = 30 * 86_400

Json = dict[str, Any]


@dataclass(frozen=True)
class Delivery:
    """A webhook request."""

    payload: bytes
    headers: dict[str, str]


@dataclass(frozen=True)
class Sale:
    """What was sold, independent of the vendor's format."""

    amount: str
    currency: str
    interval: str


class FakePaymentApi(ABC):
    #: The name of the provider in the registry.
    name: str
    #: Whether a cancelled subscription stays active until the end of the paid period.
    keeps_paid_period = True
    #: Whether the provider sends the customer back to us.
    returns_customer = True

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.subscriptions: dict[str, Json] = {}
        self.invoices: dict[str, Json] = {}
        #: The next requests get this answer, or can't be sent.
        self.failures: list[httpx.Response | Exception] = []
        #: Every answer is this text.
        self.garbage: str | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return failure
        if self.garbage is not None:
            return httpx.Response(200, text=self.garbage)
        return self.respond(request)

    def refusal(self, status: int = 400) -> httpx.Response:
        return httpx.Response(status, json=self.error(f"bad request with {SECRET}"))

    @abstractmethod
    def provider(self, webhook_secret: str = WEBHOOK_SECRET) -> IPaymentProvider: ...

    @abstractmethod
    def respond(self, request: httpx.Request) -> httpx.Response: ...

    @abstractmethod
    def error(self, message: str) -> Json: ...

    @abstractmethod
    def sale(self) -> Sale:
        """What the last checkout sells."""

    @abstractmethod
    def return_urls(self) -> tuple[str, str] | None: ...

    @abstractmethod
    def pay(self, checkout_id: str) -> str:
        """The customer pays on the page of a checkout. Returns the id of the subscription."""

    @abstractmethod
    def sell_elsewhere(self) -> str:
        """Another software sells a subscription through the same account. Returns its id."""

    @abstractmethod
    def fail_renewal(self, subscription_id: str) -> None:
        """A payment for the next period fails, and will be tried again."""

    @abstractmethod
    def will_renew(self, subscription_id: str) -> bool: ...

    @abstractmethod
    def finish(self, subscription_id: str) -> None:
        """The subscription is over."""

    @abstractmethod
    def subscription_event(self, subscription_id: str, at: int = NOW) -> Delivery: ...

    @abstractmethod
    def payment_event(self, subscription_id: str, at: int = NOW) -> Delivery:
        """A successful payment."""

    @abstractmethod
    def unrelated_event(self) -> Delivery: ...

    @abstractmethod
    def malformed_event(self) -> Delivery:
        """One with a genuine signature, but without what should be in it."""


def _id(prefix: str) -> str:
    return f"{prefix}{uuid4().hex[:14]}"


class FakeStripe(FakePaymentApi):
    name = "stripe"

    def __init__(self) -> None:
        super().__init__()
        self.checkouts: dict[str, dict[str, str]] = {}

    def provider(self, webhook_secret: str = WEBHOOK_SECRET) -> IPaymentProvider:
        http_client = stripe.HTTPXClient()
        http_client._client_async = httpx.AsyncClient(transport=httpx.MockTransport(self))
        return StripeProvider(SecretStr(SECRET), SecretStr(webhook_secret), http_client)

    def respond(self, request: httpx.Request) -> httpx.Response:
        sent = dict(parse_qsl(request.content.decode()))
        match [request.method, *request.url.path.split("/")[2:]]:
            case ["POST", "checkout", "sessions"]:
                checkout_id = _id("cs_")
                self.checkouts[checkout_id] = sent
                body = {"id": checkout_id, "url": f"https://checkout.stripe.com/{checkout_id}"}
                return httpx.Response(200, json=body)
            case ["POST", "subscriptions", subscription_id]:
                value = sent["cancel_at_period_end"].lower() == "true"
                self.subscriptions[subscription_id]["cancel_at_period_end"] = value
                return httpx.Response(200, json=self.subscriptions[subscription_id])
            case ["GET", "invoices", invoice_id]:
                return httpx.Response(200, json=self.invoices[invoice_id])
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    def error(self, message: str) -> Json:
        return {"error": {"type": "invalid_request_error", "message": message}}

    def sale(self) -> Sale:
        price = "line_items[0][price_data]"
        sent = list(self.checkouts.values())[-1]
        return Sale(
            sent[f"{price}[unit_amount]"],
            sent[f"{price}[currency]"].upper(),
            sent[f"{price}[recurring][interval]"],
        )

    def return_urls(self) -> tuple[str, str] | None:
        sent = list(self.checkouts.values())[-1]
        return sent["success_url"], sent["cancel_url"]

    def pay(self, checkout_id: str) -> str:
        sent = self.checkouts[checkout_id]
        names = ("org_id", "plan_id")
        return self._subscribe(
            {name: sent[f"subscription_data[metadata][{name}]"] for name in names}
        )

    def sell_elsewhere(self) -> str:
        return self._subscribe({"order": "7"})

    def _subscribe(self, metadata: Json) -> str:
        subscription_id = _id("sub_")
        self.subscriptions[subscription_id] = {
            "id": subscription_id,
            "object": "subscription",
            "status": "active",
            "current_period_end": NOW + MONTH,
            "cancel_at_period_end": False,
            "metadata": metadata,
        }
        return subscription_id

    def fail_renewal(self, subscription_id: str) -> None:
        self.subscriptions[subscription_id]["status"] = "past_due"

    def will_renew(self, subscription_id: str) -> bool:
        subscription = self.subscriptions[subscription_id]
        return subscription["status"] == "active" and not subscription["cancel_at_period_end"]

    def finish(self, subscription_id: str) -> None:
        self.subscriptions[subscription_id]["status"] = "canceled"

    def subscription_event(self, subscription_id: str, at: int = NOW) -> Delivery:
        return self._event(self.subscriptions[subscription_id], at)

    def payment_event(self, subscription_id: str, at: int = NOW) -> Delivery:
        invoice = {
            "id": _id("in_"),
            "object": "invoice",
            "subscription": subscription_id,
            "total": 2_905,
            "currency": "usd",
            "status": "paid",
            "created": at,
        }
        self.invoices[invoice["id"]] = invoice
        return self._event(invoice, at)

    def unrelated_event(self) -> Delivery:
        return self._event({"id": "cus_1", "object": "customer"}, NOW)

    def malformed_event(self) -> Delivery:
        return self._event({"object": "subscription"}, NOW)

    def _event(self, subject: Json, at: int) -> Delivery:
        event = {"id": _id("evt_"), "type": "e", "created": at, "data": {"object": subject}}
        payload = json.dumps(event, indent=2).encode()
        sent_at = int(time.time())
        signature = _hmac(f"{sent_at}.".encode() + payload)
        return Delivery(payload, {"Stripe-Signature": f"t={sent_at},v1={signature}"})


class FakeRazorpay(FakePaymentApi):
    name = "razorpay"
    returns_customer = False

    def __init__(self) -> None:
        super().__init__()
        self.plans: dict[str, Json] = {}
        self.ending: set[str] = set()

    def provider(self, webhook_secret: str = WEBHOOK_SECRET) -> IPaymentProvider:
        return RazorpayProvider(
            "rzp_test_1", SecretStr(SECRET), SecretStr(webhook_secret), httpx.MockTransport(self)
        )

    def respond(self, request: httpx.Request) -> httpx.Response:
        credentials = base64.b64encode(f"rzp_test_1:{SECRET}".encode()).decode()
        assert request.headers["authorization"] == f"Basic {credentials}"
        assert request.url.host == "api.razorpay.com"
        sent = json.loads(request.content or "{}")
        match [request.method, *request.url.path.split("/")[2:]]:
            case ["POST", "plans"]:
                plan = {"id": _id("plan_"), "entity": "plan", **sent}
                self.plans[plan["id"]] = plan
                return httpx.Response(200, json=plan)
            case ["POST", "subscriptions"]:
                assert sent["plan_id"] in self.plans
                assert sent["expire_by"] > time.time()
                return httpx.Response(200, json=self.subscribe(sent))
            case ["GET", "subscriptions", subscription_id]:
                return httpx.Response(200, json=self.subscriptions[subscription_id])
            case ["POST", "subscriptions", subscription_id, "cancel"]:
                return self._cancel(subscription_id, sent["cancel_at_cycle_end"])
            case ["GET", "invoices", invoice_id]:
                return httpx.Response(200, json=self.invoices[invoice_id])
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    def _cancel(self, subscription_id: str, at_cycle_end: bool) -> httpx.Response:
        subscription = self.subscriptions[subscription_id]
        over = subscription["status"] in ("cancelled", "completed", "expired")
        no_cycle = at_cycle_end and subscription["current_end"] is None
        last_cycle = at_cycle_end and subscription["remaining_count"] == 0
        if over or no_cycle or last_cycle:
            return self.refusal()
        if at_cycle_end:
            self.ending.add(subscription_id)
        else:
            subscription["status"] = "cancelled"
        return httpx.Response(200, json=subscription)

    def error(self, message: str) -> Json:
        return {"error": {"code": "BAD_REQUEST_ERROR", "description": message}}

    def sale(self) -> Sale:
        plan = list(self.plans.values())[-1]
        interval = {"monthly": "month", "yearly": "year"}[plan["period"]]
        assert plan["interval"] == 1
        return Sale(str(plan["item"]["amount"]), plan["item"]["currency"], interval)

    def return_urls(self) -> tuple[str, str] | None:
        return None

    def subscribe(self, sent: Json) -> Json:
        subscription_id = _id("sub_")
        subscription = {
            "id": subscription_id,
            "entity": "subscription",
            "status": "created",
            "current_end": None,
            "notes": [],
            "remaining_count": sent["total_count"],
            "short_url": f"https://rzp.io/i/{subscription_id}",
            **sent,
        }
        self.subscriptions[subscription_id] = subscription
        return subscription

    def pay(self, checkout_id: str) -> str:
        subscription = self.subscriptions[checkout_id]
        subscription["status"] = "active"
        subscription["current_end"] = NOW + MONTH
        subscription["remaining_count"] -= 1
        return checkout_id

    def sell_elsewhere(self) -> str:
        return self.pay(self.subscribe({"plan_id": "plan_x", "total_count": 12})["id"])

    def fail_renewal(self, subscription_id: str) -> None:
        self.subscriptions[subscription_id]["status"] = "pending"

    def will_renew(self, subscription_id: str) -> bool:
        running = self.subscriptions[subscription_id]["status"] == "active"
        return running and subscription_id not in self.ending

    def finish(self, subscription_id: str) -> None:
        self.subscriptions[subscription_id]["status"] = "cancelled"

    def subscription_event(self, subscription_id: str, at: int = NOW) -> Delivery:
        subject = {"subscription": {"entity": self.subscriptions[subscription_id]}}
        return self.event("subscription.updated", subject, at)

    def payment_event(self, subscription_id: str, at: int = NOW) -> Delivery:
        invoice_id = _id("inv_")
        self.invoices[invoice_id] = {
            "id": invoice_id,
            "entity": "invoice",
            "subscription_id": subscription_id,
            "status": "paid",
            "issued_at": at,
            "created_at": at,
            "amount": 2_905,
            "currency": "USD",
            "short_url": "https://rzp.io/i/1",
        }
        payment = {
            "id": _id("pay_"),
            "entity": "payment",
            "amount": 2_905,
            "currency": "USD",
            "status": "captured",
            "invoice_id": invoice_id,
            "created_at": at,
        }
        subject = {
            "subscription": {"entity": self.subscriptions[subscription_id]},
            "payment": {"entity": payment},
        }
        return self.event("subscription.charged", subject, at)

    def unrelated_event(self) -> Delivery:
        return self.event("refund.created", {"refund": {"entity": {"id": "rfnd_1"}}}, NOW)

    def malformed_event(self) -> Delivery:
        return self.event("subscription.updated", {"subscription": {"entity": {}}}, NOW)

    def event(self, kind: str, subject: Json, at: int) -> Delivery:
        event = {"entity": "event", "event": kind, "payload": subject, "created_at": at}
        payload = json.dumps(event, indent=2).encode()
        headers = {"X-Razorpay-Signature": _hmac(payload), "x-razorpay-event-id": _id("")}
        return Delivery(payload, headers)


class FakePayPal(FakePaymentApi):
    """Also checks signatures, as PayPal does that for us."""

    name = "paypal"
    keeps_paid_period = False

    def __init__(self) -> None:
        super().__init__()
        self.products: set[str] = set()
        self.plans: dict[str, Json] = {}
        self.sent: list[Json] = []

    def provider(self, webhook_secret: str = WEBHOOK_SECRET) -> IPaymentProvider:
        return PayPalProvider(
            "client-1", SecretStr(SECRET), webhook_secret, transport=httpx.MockTransport(self)
        )

    def respond(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api-m.paypal.com"
        path = request.url.path.split("/")[2:]
        if path == ["oauth2", "token"]:
            credentials = base64.b64encode(f"client-1:{SECRET}".encode()).decode()
            assert request.headers["authorization"] == f"Basic {credentials}"
            assert request.content == b"grant_type=client_credentials"
            return httpx.Response(200, json={"access_token": "token-1", "expires_in": 32_400})
        assert request.headers["authorization"] == "Bearer token-1"
        if path == ["notifications", "verify-webhook-signature"]:
            genuine = self._is_genuine(request.content)
            status = "SUCCESS" if genuine else "FAILURE"
            return httpx.Response(200, json={"verification_status": status})
        sent = json.loads(request.content or "{}")
        match [request.method, *path]:
            case ["POST", "catalogs", "products"]:
                product_id = _id("PROD-")
                self.products.add(product_id)
                return httpx.Response(201, json={"id": product_id})
            case ["POST", "billing", "plans"]:
                assert sent["product_id"] in self.products
                plan_id = _id("P-")
                self.plans[plan_id] = sent
                return httpx.Response(201, json={"id": plan_id, "status": "ACTIVE"})
            case ["POST", "billing", "subscriptions"]:
                assert sent["plan_id"] in self.plans
                assert len(sent["custom_id"]) <= 127
                self.sent.append(sent)
                return httpx.Response(201, json=self._subscribe(sent["custom_id"]))
            case ["GET", "billing", "subscriptions", subscription_id]:
                return httpx.Response(200, json=self.subscriptions[subscription_id])
            case ["POST", "billing", "subscriptions", subscription_id, "cancel"]:
                assert sent["reason"]
                subscription = self.subscriptions[subscription_id]
                if subscription["status"] not in ("ACTIVE", "SUSPENDED"):
                    return self.refusal(422)
                self.finish(subscription_id)
                return httpx.Response(204)
            case ["GET", "payments", "sale", sale_id]:
                return httpx.Response(200, json=self.invoices[sale_id])
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    def _is_genuine(self, body: bytes) -> bool:
        # The event has to be in there as it was sent, so its bytes are cut out.
        start, payload = body[:-1].split(b'"webhook_event": ', 1)
        fields = json.loads(start.rstrip(b", ") + b"}")
        return hmac.compare_digest(
            fields["transmission_sig"].encode(),
            _transmission_signature(
                fields["transmission_id"],
                fields["transmission_time"],
                fields["webhook_id"],
                payload,
            ).encode(),
        )

    def error(self, message: str) -> Json:
        return {"name": "UNPROCESSABLE_ENTITY", "message": message, "debug_id": "1"}

    def sale(self) -> Sale:
        [cycle] = list(self.plans.values())[-1]["billing_cycles"]
        assert cycle["frequency"]["interval_count"] == 1
        assert cycle["total_cycles"] == 0
        price = cycle["pricing_scheme"]["fixed_price"]
        return Sale(
            str(int(float(price["value"]) * 100)),
            price["currency_code"],
            cycle["frequency"]["interval_unit"].lower(),
        )

    def return_urls(self) -> tuple[str, str] | None:
        context = self.sent[-1]["application_context"]
        return context["return_url"], context["cancel_url"]

    def _subscribe(self, custom_id: str) -> Json:
        subscription_id = _id("I-")
        links = [
            {"rel": "edit", "href": "https://api-m.paypal.com/x"},
            {"rel": "approve", "href": f"https://www.paypal.com/{subscription_id}"},
        ]
        subscription = {
            "id": subscription_id,
            "status": "APPROVAL_PENDING",
            "custom_id": custom_id,
            "links": links,
        }
        self.subscriptions[subscription_id] = subscription
        return subscription

    def pay(self, checkout_id: str) -> str:
        self.subscriptions[checkout_id].update(
            status="ACTIVE",
            billing_info={
                "failed_payments_count": 0,
                "last_payment": {"time": _iso(NOW)},
                "next_billing_time": _iso(NOW + MONTH),
            },
        )
        return checkout_id

    def sell_elsewhere(self) -> str:
        return self.pay(self._subscribe("order 7")["id"])

    def fail_renewal(self, subscription_id: str) -> None:
        self.subscriptions[subscription_id]["billing_info"]["failed_payments_count"] = 1

    def will_renew(self, subscription_id: str) -> bool:
        return self.subscriptions[subscription_id]["status"] == "ACTIVE"

    def finish(self, subscription_id: str) -> None:
        self.subscriptions[subscription_id]["status"] = "CANCELLED"
        self.subscriptions[subscription_id]["billing_info"].pop("next_billing_time")

    def subscription_event(self, subscription_id: str, at: int = NOW) -> Delivery:
        return self.event("subscription", {"id": subscription_id}, at)

    def payment_event(self, subscription_id: str, at: int = NOW) -> Delivery:
        sale = {
            "id": _id("SALE"),
            "state": "completed",
            "amount": {"total": "29.05", "currency": "USD"},
            "billing_agreement_id": subscription_id,
            "create_time": _iso(at),
        }
        self.invoices[sale["id"]] = sale
        return self.event("sale", sale, at)

    def unrelated_event(self) -> Delivery:
        return self.event("plan", {"id": "P-1"}, NOW)

    def malformed_event(self) -> Delivery:
        return self.event("subscription", {}, NOW)

    def event(self, kind: str, resource: Json, at: int) -> Delivery:
        event = {
            "id": _id("WH-"),
            "event_type": "E",
            "create_time": _iso(at),
            "resource_type": kind,
            "resource": resource,
        }
        payload = json.dumps(event, indent=2).encode()
        sent = (_id("t"), _iso(NOW))
        return Delivery(
            payload,
            {
                "PAYPAL-AUTH-ALGO": "SHA256withRSA",
                "PAYPAL-CERT-URL": "https://api.paypal.com/v1/notifications/certs/CERT-1",
                "PAYPAL-TRANSMISSION-ID": sent[0],
                "PAYPAL-TRANSMISSION-TIME": sent[1],
                "PAYPAL-TRANSMISSION-SIG": _transmission_signature(*sent, WEBHOOK_SECRET, payload),
            },
        )


def _hmac(signed: bytes) -> str:
    return hmac.new(WEBHOOK_SECRET.encode(), signed, hashlib.sha256).hexdigest()


def _transmission_signature(sent_id: str, sent_at: str, webhook_id: str, payload: bytes) -> str:
    """What PayPal signs. Real signatures use its private key instead of an HMAC."""
    signed = f"{sent_id}|{sent_at}|{webhook_id}|{zlib.crc32(payload)}"
    return hmac.new(b"PayPal's private key", signed.encode(), hashlib.sha256).hexdigest()


def _iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
