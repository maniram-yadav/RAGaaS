"""`StripeProvider` against a mocked Stripe HTTP API.

The transport is mocked rather than the SDK, so the real `stripe` code runs
without any network access. Webhooks are signed here the way Stripe documents it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl
from uuid import UUID

import httpx
import pytest
import stripe
from pydantic import SecretStr

from app.domain.billing import (
    CheckoutSession,
    InvoiceStatus,
    PaymentProviderError,
    Plan,
    PlanInterval,
    ProviderInvoice,
    ProviderSubscription,
    SubscriptionStatus,
    WebhookEvent,
    WebhookVerificationError,
)
from app.infrastructure.payment.stripe_provider import StripeProvider

SECRET_KEY = "sk_" + "test_" + "verysecretverysecret"
WEBHOOK_SECRET = "whsec_" + "verysecret"
PLAN = Plan(
    id=UUID("5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0002"),
    name="Pro",
    price_cents=2_900,
    currency="USD",
    interval=PlanInterval.YEAR,
    quotas_json={"max_docs": 500},
)
CREATED = 1_700_000_000
PERIOD_END = 1_702_592_000
MISSING = object()


def _subscription(**changes: Any) -> dict[str, Any]:
    return _changed(
        {
            "id": "sub_1",
            "object": "subscription",
            "status": "active",
            "current_period_end": PERIOD_END,
            "cancel_at_period_end": False,
            "items": {"object": "list", "data": [{"id": "si_1", "object": "subscription_item"}]},
            "metadata": {"org_id": "org-1", "plan_id": str(PLAN.id)},
        },
        changes,
    )


def _invoice(**changes: Any) -> dict[str, Any]:
    return _changed(
        {
            "id": "in_1",
            "object": "invoice",
            "subscription": "sub_1",
            "total": 2_900,
            "amount_paid": 0,
            "currency": "usd",
            "status": "open",
            "created": CREATED,
            "status_transitions": {"finalized_at": CREATED + 3600, "paid_at": None},
            "hosted_invoice_url": "https://invoice.stripe.com/i/1",
        },
        changes,
    )


def _changed(body: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in {**body, **changes}.items() if value is not MISSING}


SUBSCRIPTION = ProviderSubscription(
    id="sub_1",
    status=SubscriptionStatus.ACTIVE,
    current_period_end=datetime.fromtimestamp(PERIOD_END, UTC),
    cancel_at_period_end=False,
    org_id="org-1",
    plan_id=PLAN.id,
)
INVOICE = ProviderInvoice(
    id="in_1",
    subscription_id="sub_1",
    amount_cents=2_900,
    currency="USD",
    status=InvoiceStatus.OPEN,
    issued_at=datetime.fromtimestamp(CREATED + 3600, UTC),
    url="https://invoice.stripe.com/i/1",
)


def _provider(handler: Callable[[httpx.Request], httpx.Response]) -> StripeProvider:
    http_client = stripe.HTTPXClient()
    http_client._client_async = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return StripeProvider(SecretStr(SECRET_KEY), SecretStr(WEBHOOK_SECRET), http_client)


def _answering(body: Any, requests: list[httpx.Request] | None = None) -> StripeProvider:
    def respond(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return httpx.Response(200, json=body)

    return _provider(respond)


def _offline() -> StripeProvider:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Unexpected request to {request.url}")

    return _provider(refuse)


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait out the SDK's real backoff between retries."""
    monkeypatch.setattr(stripe.HTTPClient, "_sleep_time_seconds", lambda *_args, **_kwargs: 0)


CALLS = [
    pytest.param(
        lambda provider: provider.create_checkout_session(
            plan=PLAN, org_id="org-1", success_url="https://a/ok", cancel_url="https://a/no"
        ),
        id="create_checkout_session",
    ),
    pytest.param(lambda provider: provider.cancel_subscription("sub_1"), id="cancel_subscription"),
    pytest.param(lambda provider: provider.get_invoice("in_1"), id="get_invoice"),
]

# --- Requests ------------------------------------------------------------------


async def test_create_checkout_session_sells_the_plan_to_the_organization() -> None:
    requests: list[httpx.Request] = []
    body = {"id": "cs_1", "object": "checkout.session", "url": "https://checkout.stripe.com/1"}

    session = await _answering(body, requests).create_checkout_session(
        plan=PLAN, org_id="org-1", success_url="https://a/ok?x=1&y=2", cancel_url="https://a/no"
    )

    assert session == CheckoutSession(id="cs_1", url="https://checkout.stripe.com/1")
    [request] = requests
    assert (request.method, request.url) == ("POST", "https://api.stripe.com/v1/checkout/sessions")
    assert request.headers["authorization"] == f"Bearer {SECRET_KEY}"
    price = "line_items[0][price_data]"
    assert dict(parse_qsl(request.content.decode())) == {
        "mode": "subscription",
        "line_items[0][quantity]": "1",
        f"{price}[currency]": "usd",
        f"{price}[unit_amount]": "2900",
        f"{price}[recurring][interval]": "year",
        f"{price}[product_data][name]": "Pro",
        "subscription_data[metadata][org_id]": "org-1",
        "subscription_data[metadata][plan_id]": str(PLAN.id),
        "success_url": "https://a/ok?x=1&y=2",
        "cancel_url": "https://a/no",
    }


async def test_cancel_subscription_keeps_it_until_the_end_of_the_paid_period() -> None:
    requests: list[httpx.Request] = []

    subscription = await _answering(
        _subscription(cancel_at_period_end=True), requests
    ).cancel_subscription("sub_1")

    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.cancel_at_period_end
    assert subscription.current_period_end == SUBSCRIPTION.current_period_end
    [request] = requests
    assert (request.method, request.url) == (
        "POST",
        "https://api.stripe.com/v1/subscriptions/sub_1",
    )
    # How a boolean is spelled is up to the SDK: "True" before its version 12.0.1.
    assert request.content.decode().lower() == "cancel_at_period_end=true"


async def test_get_invoice() -> None:
    requests: list[httpx.Request] = []

    assert await _answering(_invoice(), requests).get_invoice("in_1") == INVOICE

    [request] = requests
    assert (request.method, request.url) == ("GET", "https://api.stripe.com/v1/invoices/in_1")


@pytest.mark.parametrize("status", list(InvoiceStatus))
async def test_every_invoice_status_is_known(status: InvoiceStatus) -> None:
    invoice = await _answering(_invoice(status=status.value)).get_invoice("in_1")

    assert invoice.status is status


async def test_a_draft_invoice_has_no_date_of_issue_or_page_yet() -> None:
    draft = _invoice(status="draft", status_transitions={}, hosted_invoice_url=None)

    invoice = await _answering(draft).get_invoice("in_1")

    assert invoice.issued_at == datetime.fromtimestamp(CREATED, UTC)
    assert invoice.url is None


# --- Failing requests ----------------------------------------------------------


@pytest.mark.parametrize("call", CALLS)
async def test_a_refused_request_is_an_error_without_secrets(
    call: Callable[[StripeProvider], Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    body = {"error": {"type": "invalid_request_error", "code": "no_such", "message": "Vendor text"}}
    provider = _provider(
        lambda _request: httpx.Response(400, json=body, headers={"request-id": "req_1"})
    )

    with pytest.raises(PaymentProviderError) as error:
        await call(provider)

    assert str(error.value) == (
        "Stripe request failed: InvalidRequestError status=400 code=no_such request_id=req_1"
    )
    shown = "".join(traceback.format_exception(error.value))
    assert "Vendor text" not in shown
    for secret in (SECRET_KEY, WEBHOOK_SECRET):
        assert secret not in shown + caplog.text


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("failure", ["status", "network"])
async def test_temporary_failures_are_retried_as_the_same_request(
    call: Callable[[StripeProvider], Any], failure: str
) -> None:
    requests: list[httpx.Request] = []

    def fail(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if failure == "network":
            raise httpx.ConnectError("Vendor text")
        return httpx.Response(503, json={"error": {"message": "Vendor text"}})

    with pytest.raises(PaymentProviderError, match="status=503|APIConnectionError") as error:
        await call(_provider(fail))

    assert "Vendor text" not in "".join(traceback.format_exception(error.value))
    assert len(requests) == 3
    assert len({request.headers.get("idempotency-key") for request in requests}) == 1
    if requests[0].method == "POST":
        assert requests[0].headers["idempotency-key"]


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("body", [{}, [], None, "text", {"id": "x", "url": None, "status": "new"}])
async def test_a_malformed_response_is_an_error(
    call: Callable[[StripeProvider], Any], body: Any
) -> None:
    with pytest.raises(PaymentProviderError, match="^Stripe request failed: "):
        await call(_answering(body))


@pytest.mark.parametrize(
    ("secret_key", "webhook_secret", "name"),
    [("", WEBHOOK_SECRET, "STRIPE_SECRET_KEY"), (SECRET_KEY, "", "STRIPE_WEBHOOK_SECRET")],
)
def test_both_secrets_are_required(secret_key: str, webhook_secret: str, name: str) -> None:
    with pytest.raises(PaymentProviderError, match=f"^{name} is not set$"):
        StripeProvider(SecretStr(secret_key), SecretStr(webhook_secret))


# --- Webhooks ------------------------------------------------------------------


def _payload(subject: Any, **changes: Any) -> bytes:
    event = {
        "id": "evt_1",
        "object": "event",
        "type": "some.event",
        "created": CREATED,
        "data": {"object": subject},
    }
    return json.dumps(_changed(event, changes)).encode()


def _sign(payload: bytes, secret: str = WEBHOOK_SECRET, age: int = 0) -> dict[str, str]:
    timestamp = int(time.time()) - age
    signed = f"{timestamp}.".encode() + payload
    signature = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return {"Stripe-Signature": f"t={timestamp},v1={signature}"}


async def _receive(payload: bytes) -> WebhookEvent:
    return await _offline().handle_webhook(payload, _sign(payload))


async def test_handle_webhook_reports_a_subscription() -> None:
    event = await _receive(_payload(_subscription(), type="customer.subscription.created"))

    assert event == WebhookEvent(
        id="evt_1",
        type="customer.subscription.created",
        occurred_at=datetime.fromtimestamp(CREATED, UTC),
        subscription=SUBSCRIPTION,
    )


async def test_handle_webhook_reports_an_invoice() -> None:
    event = await _receive(_payload(_invoice(status="paid"), type="invoice.paid"))

    assert event.subscription is None
    assert event.invoice is not None
    assert event.invoice.status is InvoiceStatus.PAID
    assert event.invoice.subscription_id == "sub_1"


@pytest.mark.parametrize(
    "subject",
    [
        {"id": "cs_1", "object": "checkout.session", "subscription": "sub_1"},
        # The preview of `invoice.upcoming`.
        _invoice(id=MISSING),
    ],
)
async def test_events_about_anything_else_can_be_ignored(subject: dict[str, Any]) -> None:
    event = await _receive(_payload(subject))

    assert (event.id, event.subscription, event.invoice) == ("evt_1", None, None)


async def test_a_repeated_delivery_has_the_same_event_id() -> None:
    """Stripe signs every delivery anew, so only the id tells that it is the same event."""
    payload = _payload(_subscription())
    provider = _offline()

    first = await provider.handle_webhook(payload, _sign(payload, age=60))
    second = await provider.handle_webhook(payload, _sign(payload))

    assert first == second


@pytest.mark.parametrize(
    ("stripe_status", "status"),
    [
        ("incomplete", SubscriptionStatus.PENDING),
        ("incomplete_expired", SubscriptionStatus.CANCELED),
        ("trialing", SubscriptionStatus.TRIALING),
        ("active", SubscriptionStatus.ACTIVE),
        ("past_due", SubscriptionStatus.PAST_DUE),
        ("unpaid", SubscriptionStatus.SUSPENDED),
        ("paused", SubscriptionStatus.SUSPENDED),
        ("canceled", SubscriptionStatus.CANCELED),
    ],
)
async def test_every_subscription_status_is_known(
    stripe_status: str, status: SubscriptionStatus
) -> None:
    event = await _receive(_payload(_subscription(status=stripe_status)))

    assert event.subscription is not None
    assert event.subscription.status is status


async def test_events_of_newer_api_versions_are_understood() -> None:
    """2025-03-31 moved these fields, and the version of events is set at Stripe, not here."""
    subscription = _subscription(
        current_period_end=MISSING, items={"data": [{"current_period_end": PERIOD_END}]}
    )
    parent = {
        "type": "subscription_details",
        "subscription_details": {"subscription": "sub_1"},
    }

    assert (await _receive(_payload(subscription))).subscription == SUBSCRIPTION
    event = await _receive(_payload(_invoice(subscription=MISSING, parent=parent)))
    assert event.invoice == INVOICE


@pytest.mark.parametrize("metadata", [{}, None, {"plan_id": "gold"}])
async def test_a_subscription_sold_by_other_means_has_no_organization_or_plan(
    metadata: dict[str, str] | None,
) -> None:
    event = await _receive(_payload(_subscription(metadata=metadata)))

    assert event.subscription is not None
    assert (event.subscription.org_id, event.subscription.plan_id) == (None, None)


async def test_an_invoice_without_a_subscription() -> None:
    event = await _receive(_payload(_invoice(subscription=None, parent=None)))

    assert event.invoice is not None
    assert event.invoice.subscription_id is None


@pytest.mark.parametrize("name", ["stripe-signature", "STRIPE-SIGNATURE"])
async def test_the_case_of_header_names_does_not_matter(name: str) -> None:
    payload = _payload(_subscription())
    headers = {name: _sign(payload)["Stripe-Signature"], "Host": "example.com"}

    assert (await _offline().handle_webhook(payload, headers)).id == "evt_1"


async def test_a_tampered_payload_is_refused() -> None:
    payload = _payload(_subscription())
    tampered = payload.replace(b"org-1", b"org-2")
    assert tampered != payload

    with pytest.raises(WebhookVerificationError) as error:
        await _offline().handle_webhook(tampered, _sign(payload))

    # The SDK's exception has the whole payload.
    assert error.value.__context__ is None


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Stripe-Signature": ""},
        {"Stripe-Signature": "nonsense"},
        {"Stripe-Signature": f"t={int(time.time())}"},
        {"Stripe-Signature": f"t={int(time.time())},v1="},
        {"Stripe-Signature": f"t={int(time.time())},v1=\u00e9"},
        _sign(_payload(_subscription()), secret="whsec_other"),
        _sign(_payload(_subscription()), secret=""),
        _sign(_payload(_subscription()), age=3600),
    ],
)
async def test_an_invalid_signature_is_refused(headers: dict[str, str]) -> None:
    with pytest.raises(WebhookVerificationError, match="no valid signature"):
        await _offline().handle_webhook(_payload(_subscription()), headers)


async def test_a_payload_that_is_not_text_is_refused() -> None:
    with pytest.raises(WebhookVerificationError):
        await _offline().handle_webhook(b"\xff", _sign(b"\xff"))


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"[]",
        b"{",
        _payload(None),
        _payload(_subscription(), id=MISSING),
        _payload(_subscription(), created=None),
        _payload(_subscription(status="new")),
        _payload(_subscription(current_period_end=MISSING)),
        _payload(_invoice(total=None)),
    ],
)
async def test_a_signed_but_malformed_event_is_an_error_but_not_a_forgery(payload: bytes) -> None:
    with pytest.raises(PaymentProviderError, match="malformed event") as error:
        await _receive(payload)

    assert not isinstance(error.value, WebhookVerificationError)
