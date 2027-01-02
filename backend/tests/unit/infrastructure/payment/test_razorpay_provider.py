"""What is particular to `RazorpayProvider`. The contract tests have the rest."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from app.domain.billing import (
    InvoiceStatus,
    PaymentProviderError,
    Plan,
    PlanInterval,
    SubscriptionStatus,
    WebhookEvent,
    WebhookVerificationError,
)
from app.infrastructure.payment import http_api
from app.infrastructure.payment.razorpay_provider import RazorpayProvider
from tests.contract.payment_backends import NOW, FakeRazorpay

PLAN = Plan(
    UUID("5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0002"), "Pro", 99_900, "INR", PlanInterval.MONTH, {}
)


@pytest.fixture(autouse=True)
def _retry_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_api, "_RETRY_DELAY", 0)


@pytest.fixture
def api() -> FakeRazorpay:
    return FakeRazorpay()


def _subscription(api: FakeRazorpay, **changes: Any) -> str:
    """Store a subscription and return its id."""
    created = api.subscribe({"total_count": 12, "notes": {}})
    created.update({"current_end": NOW, **changes})
    return str(created["id"])


async def _receive(api: FakeRazorpay, subject: dict[str, Any]) -> WebhookEvent:
    delivery = api.event("some.event", subject, NOW)
    return await api.provider().handle_webhook(delivery.payload, delivery.headers)


# --- Checkout ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("interval", "period", "count"),
    [(PlanInterval.MONTH, "monthly", 120), (PlanInterval.YEAR, "yearly", 10)],
)
async def test_a_checkout_creates_a_plan_and_a_subscription(
    api: FakeRazorpay, interval: PlanInterval, period: str, count: int
) -> None:
    plan = Plan(PLAN.id, "Pro", 99_900, "INR", interval, {})

    session = await api.provider().create_checkout_session(
        plan=plan, org_id="org-1", success_url="https://a/ok", cancel_url="https://a/no"
    )

    create_plan, create_subscription = api.requests
    assert json.loads(create_plan.content) == {
        "period": period,
        "interval": 1,
        "item": {"name": "Pro", "amount": 99_900, "currency": "INR"},
    }
    sent = json.loads(create_subscription.content)
    assert sent.pop("expire_by") == pytest.approx(time.time() + 86_400, abs=60)
    # Unknown fields, such as a return URL, would be refused.
    assert sent == {
        "plan_id": next(iter(api.plans)),
        "total_count": count,
        "notes": {"org_id": "org-1", "plan_id": str(PLAN.id)},
    }
    assert session.url == api.subscriptions[session.id]["short_url"]


# --- Webhooks ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("razorpay_status", "status"),
    [
        ("created", SubscriptionStatus.PENDING),
        ("authenticated", SubscriptionStatus.PENDING),
        ("active", SubscriptionStatus.ACTIVE),
        ("pending", SubscriptionStatus.PAST_DUE),
        ("halted", SubscriptionStatus.SUSPENDED),
        ("paused", SubscriptionStatus.SUSPENDED),
        ("cancelled", SubscriptionStatus.CANCELED),
        ("completed", SubscriptionStatus.CANCELED),
        ("expired", SubscriptionStatus.CANCELED),
    ],
)
async def test_every_subscription_status_is_known(
    api: FakeRazorpay, razorpay_status: str, status: SubscriptionStatus
) -> None:
    entity = api.subscriptions[_subscription(api, status=razorpay_status)]

    event = await _receive(api, {"subscription": {"entity": entity}})

    assert event.subscription is not None
    assert event.subscription.status is status


async def test_a_subscription_without_a_period_or_notes(api: FakeRazorpay) -> None:
    """`notes` is an empty list if there are none."""
    entity = api.subscriptions[_subscription(api, current_end=None, notes=[])]

    event = await _receive(api, {"subscription": {"entity": entity}})

    assert event.subscription is not None
    assert event.subscription.current_period_end is None
    assert (event.subscription.org_id, event.subscription.plan_id) == (None, None)


async def test_the_documented_sample_of_a_charge(api: FakeRazorpay) -> None:
    """Shortened from https://razorpay.com/docs/webhooks/payloads/subscriptions/."""
    subscription = {
        "id": "sub_DEX6xcJ1HSW4CR",
        "entity": "subscription",
        "plan_id": "plan_BvrFKjSxauOH7N",
        "status": "active",
        "current_start": 1570213800,
        "current_end": 1572892200,
        "notes": {"Important": "Notes for Internal Reference"},
        "remaining_count": 11,
    }
    payment = {
        "id": "pay_DEXFWroJ6LikKT",
        "entity": "payment",
        "amount": 100000,
        "currency": "INR",
        "status": "captured",
        "invoice_id": "inv_DEXFWVuM6rPqlK",
        "created_at": 1567690382,
    }

    event = await _receive(
        api, {"subscription": {"entity": subscription}, "payment": {"entity": payment}}
    )

    assert event.subscription is not None
    assert event.subscription.current_period_end == datetime.fromtimestamp(1572892200, UTC)
    assert event.invoice is not None
    assert event.invoice.id == "inv_DEXFWVuM6rPqlK"
    assert event.invoice.subscription_id == "sub_DEX6xcJ1HSW4CR"
    assert event.invoice.amount_cents == 100_000


@pytest.mark.parametrize("change", [{"status": "failed"}, {"invoice_id": None}])
async def test_other_payments_are_no_paid_invoice(
    api: FakeRazorpay, change: dict[str, Any]
) -> None:
    """Such as a failed one, or the small one that only checks a card."""
    payment = {"status": "captured", "invoice_id": "inv_1", "amount": 5, **change}
    entity = api.subscriptions[_subscription(api)]

    event = await _receive(
        api, {"subscription": {"entity": entity}, "payment": {"entity": payment}}
    )

    assert event.subscription is not None
    assert event.invoice is None


@pytest.mark.parametrize(
    ("razorpay_status", "status"),
    [
        ("draft", InvoiceStatus.DRAFT),
        ("issued", InvoiceStatus.OPEN),
        ("partially_paid", InvoiceStatus.OPEN),
        ("paid", InvoiceStatus.PAID),
        ("cancelled", InvoiceStatus.VOID),
        ("expired", InvoiceStatus.VOID),
        ("deleted", InvoiceStatus.VOID),
    ],
)
async def test_events_about_invoices(
    api: FakeRazorpay, razorpay_status: str, status: InvoiceStatus
) -> None:
    invoice = {
        "id": "inv_1",
        "status": razorpay_status,
        "issued_at": None,
        "created_at": NOW,
        "amount": 5,
        "currency": "INR",
        "short_url": "https://rzp.io/i/1",
    }

    event = await _receive(api, {"invoice": {"entity": invoice}})

    assert event.subscription is None
    assert event.invoice is not None
    assert event.invoice.status is status
    assert event.invoice.issued_at == datetime.fromtimestamp(NOW, UTC)
    # Made with Razorpay's own tool for invoices.
    assert event.invoice.subscription_id is None
    assert event.invoice.url == "https://rzp.io/i/1"


async def test_the_time_is_found_inside_of_the_payload(api: FakeRazorpay) -> None:
    """As in the documented sample of `subscription.activated`."""
    delivery = api.event("some.event", {"created_at": 5}, 0)

    event = await api.provider().handle_webhook(delivery.payload, delivery.headers)

    assert event.occurred_at == datetime.fromtimestamp(5, UTC)


async def test_an_event_without_an_id_is_not_accepted(api: FakeRazorpay) -> None:
    """Otherwise a repeated delivery couldn't be recognized."""
    delivery = api.unrelated_event()
    del delivery.headers["x-razorpay-event-id"]

    with pytest.raises(PaymentProviderError, match="malformed event") as error:
        await api.provider().handle_webhook(delivery.payload, delivery.headers)
    assert not isinstance(error.value, WebhookVerificationError)


# --- Cancelling ----------------------------------------------------------------


@pytest.mark.parametrize("status", ["created", "authenticated", "pending", "halted", "paused"])
async def test_what_is_not_paid_ends_at_once(api: FakeRazorpay, status: str) -> None:
    subscription_id = _subscription(api, status=status)

    cancelled = await api.provider().cancel_subscription(subscription_id)

    assert json.loads(api.requests[-1].content) == {"cancel_at_cycle_end": False}
    assert cancelled.status is SubscriptionStatus.CANCELED
    assert not cancelled.cancel_at_period_end


@pytest.mark.parametrize("status", ["cancelled", "completed", "expired"])
async def test_what_is_over_is_not_cancelled_again(api: FakeRazorpay, status: str) -> None:
    subscription_id = _subscription(api, status=status)

    cancelled = await api.provider().cancel_subscription(subscription_id)

    assert cancelled.status is SubscriptionStatus.CANCELED
    assert [request.method for request in api.requests] == ["GET"]


async def test_the_last_period_needs_no_cancelling(api: FakeRazorpay) -> None:
    """Razorpay would refuse it."""
    subscription_id = _subscription(api, status="active", remaining_count=0)

    cancelled = await api.provider().cancel_subscription(subscription_id)

    assert cancelled.status is SubscriptionStatus.ACTIVE
    assert cancelled.cancel_at_period_end
    assert [request.method for request in api.requests] == ["GET"]


async def test_a_cancellation_whose_answer_was_lost_is_no_error(api: FakeRazorpay) -> None:
    subscription_id = _subscription(api, status="halted")
    answered = []

    def lose_the_first(request: httpx.Request) -> httpx.Response:
        response = api(request)
        if request.method == "POST" and not answered:
            answered.append(response)
            raise httpx.ReadTimeout("slow")
        return response

    provider = RazorpayProvider(
        "rzp_test_1",
        SecretStr("very-secret-key"),
        SecretStr("x"),
        httpx.MockTransport(lose_the_first),
    )

    cancelled = await provider.cancel_subscription(subscription_id)

    assert cancelled.status is SubscriptionStatus.CANCELED


async def test_a_refused_cancellation_is_an_error(
    api: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such as while another change of the subscription is running."""
    subscription_id = _subscription(api, status="active")
    monkeypatch.setattr(api, "_cancel", lambda *_args: api.refusal())

    with pytest.raises(PaymentProviderError) as error:
        await api.provider().cancel_subscription(subscription_id)

    assert str(error.value) == "Razorpay request failed: status=400 code=BAD_REQUEST_ERROR"


# --- Errors and credentials ----------------------------------------------------


async def test_an_error_code_that_is_a_sentence_is_dropped(api: FakeRazorpay) -> None:
    api.failures = [httpx.Response(400, json={"error": {"code": "Wrong key very-secret-key"}})]

    with pytest.raises(PaymentProviderError) as error:
        await api.provider().get_invoice("inv_1")

    assert str(error.value) == "Razorpay request failed: status=400"


async def test_ids_cannot_change_the_path(api: FakeRazorpay) -> None:
    api.failures = [api.refusal(404)]

    with pytest.raises(PaymentProviderError):
        await api.provider().get_invoice("../plans?x=1")

    assert api.requests[0].url.raw_path == b"/v1/invoices/..%2Fplans%3Fx%3D1"


@pytest.mark.parametrize(
    ("values", "name"),
    [
        (("", "b", "c"), "RAZORPAY_KEY_ID"),
        (("a", "", "c"), "RAZORPAY_KEY_SECRET"),
        (("a", "b", ""), "RAZORPAY_WEBHOOK_SECRET"),
    ],
)
def test_all_credentials_are_required(values: tuple[str, str, str], name: str) -> None:
    key_id, key_secret, webhook_secret = values

    with pytest.raises(PaymentProviderError, match=f"^{name} is not set$"):
        RazorpayProvider(key_id, SecretStr(key_secret), SecretStr(webhook_secret))


async def test_nothing_of_an_error_is_logged(
    api: FakeRazorpay, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api.failures = [api.refusal()]

    with pytest.raises(PaymentProviderError):
        await api.provider().get_invoice("1")

    assert "very-secret" not in caplog.text
