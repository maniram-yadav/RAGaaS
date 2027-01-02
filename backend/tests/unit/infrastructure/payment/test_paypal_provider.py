"""What is particular to `PayPalProvider`. The contract tests have the rest."""

from __future__ import annotations

import json
import logging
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
    WebhookVerificationError,
)
from app.infrastructure.payment import http_api, paypal_provider
from app.infrastructure.payment.paypal_provider import PayPalProvider
from tests.contract.payment_backends import NOW, FakePayPal

PLAN = Plan(
    UUID("5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0002"), "Pro", 2_900, "USD", PlanInterval.MONTH, {}
)


@pytest.fixture(autouse=True)
def _retry_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_api, "_RETRY_DELAY", 0)


@pytest.fixture
def api() -> FakePayPal:
    return FakePayPal()


async def _checkout(provider: Any, plan: Plan = PLAN) -> str:
    session = await provider.create_checkout_session(
        plan=plan, org_id="org-1", success_url="https://a/ok", cancel_url="https://a/no"
    )
    return str(session.id)


def _paths(api: FakePayPal) -> list[str]:
    return [request.url.path.removeprefix("/v1/") for request in api.requests]


# --- Checkout ------------------------------------------------------------------


async def test_a_checkout_creates_a_product_a_plan_and_a_subscription(api: FakePayPal) -> None:
    subscription_id = await _checkout(api.provider())

    # One token is enough for all of them.
    assert _paths(api) == [
        "oauth2/token",
        "catalogs/products",
        "billing/plans",
        "billing/subscriptions",
    ]
    [sent] = api.sent
    assert sent["custom_id"] == f"{PLAN.id}:org-1"
    assert sent["application_context"]["user_action"] == "SUBSCRIBE_NOW"
    created = api.requests[1:]
    assert len({request.headers["paypal-request-id"] for request in created}) == 3
    assert api.subscriptions[subscription_id]["status"] == "APPROVAL_PENDING"


async def test_every_attempt_has_the_same_request_id(api: FakePayPal) -> None:
    provider = api.provider()
    await _checkout(provider)
    api.requests.clear()
    api.failures = [api.refusal(503), api.refusal(503)]

    await _checkout(provider)

    assert _paths(api)[:3] == ["catalogs/products"] * 3
    assert len({request.headers["paypal-request-id"] for request in api.requests[:3]}) == 1


@pytest.mark.parametrize(
    ("amount", "currency", "value"),
    [
        (2_900, "USD", "29"),
        (2_905, "USD", "29.05"),
        (5, "EUR", "0.05"),
        (2_900, "JPY", "2900"),
        # PayPal refuses decimals for these, though they have a smaller unit.
        (500_000, "HUF", "5000"),
    ],
)
async def test_amounts_are_written_like_paypal_wants_them(
    api: FakePayPal, amount: int, currency: str, value: str
) -> None:
    await _checkout(api.provider(), Plan(PLAN.id, "Pro", amount, currency, PlanInterval.MONTH, {}))

    [plan] = api.plans.values()
    price = plan["billing_cycles"][0]["pricing_scheme"]["fixed_price"]
    assert price == {"value": value, "currency_code": currency}


async def test_the_sandbox_has_another_address() -> None:
    hosts = []

    def respond(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(401, json={"error": "invalid_client"})

    provider = PayPalProvider("a", SecretStr("b"), "c", True, httpx.MockTransport(respond))

    with pytest.raises(PaymentProviderError) as error:
        await provider.get_invoice("1")

    assert str(error.value) == "PayPal request failed: status=401 code=invalid_client"
    assert hosts == ["api-m.sandbox.paypal.com"]


async def test_an_expired_token_is_replaced(
    api: FakePayPal, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_000.0
    monkeypatch.setattr(paypal_provider.time, "monotonic", lambda: now)
    provider = api.provider()
    await _checkout(provider)
    now += 32_400 - 61
    await _checkout(provider)
    assert _paths(api).count("oauth2/token") == 1

    now += 1
    await _checkout(provider)

    assert _paths(api).count("oauth2/token") == 2


# --- Webhooks ------------------------------------------------------------------


async def test_paypal_gets_the_event_exactly_as_it_was_received(api: FakePayPal) -> None:
    delivery = api.unrelated_event()

    await api.provider().handle_webhook(delivery.payload, delivery.headers)

    body = api.requests[-1].content
    assert body.endswith(b', "webhook_event": ' + delivery.payload + b"}")
    assert json.loads(body)["webhook_id"] == "very-secret-webhook-key"


@pytest.mark.parametrize(
    "payload",
    [b'{}, "webhook_event": {}', b'{}, "webhook_id": "x"', b"[]", "{}".encode("utf-16"), b"1"],
)
async def test_what_could_change_the_question_is_not_sent_to_paypal(
    api: FakePayPal, payload: bytes
) -> None:
    headers = api.unrelated_event().headers

    with pytest.raises(WebhookVerificationError):
        await api.provider().handle_webhook(payload, headers)

    assert api.requests == []


@pytest.mark.parametrize(("status", "refused"), [(400, True), (422, True), (401, False)])
async def test_only_paypals_opinion_of_the_signature_makes_a_forgery(
    api: FakePayPal, status: int, refused: bool
) -> None:
    """Not that our own credentials are wrong: then the event has to be sent again."""
    provider = api.provider()
    await _checkout(provider)  # Gets the token.
    api.failures = [api.refusal(status)]
    delivery = api.unrelated_event()

    with pytest.raises(PaymentProviderError) as error:
        await provider.handle_webhook(delivery.payload, delivery.headers)

    assert isinstance(error.value, WebhookVerificationError) is refused


@pytest.mark.parametrize(
    ("paypal_status", "status"),
    [
        ("APPROVAL_PENDING", SubscriptionStatus.PENDING),
        ("APPROVED", SubscriptionStatus.PENDING),
        ("ACTIVE", SubscriptionStatus.ACTIVE),
        ("SUSPENDED", SubscriptionStatus.SUSPENDED),
        ("CANCELLED", SubscriptionStatus.CANCELED),
        ("EXPIRED", SubscriptionStatus.CANCELED),
    ],
)
async def test_every_subscription_status_is_known(
    api: FakePayPal, paypal_status: str, status: SubscriptionStatus
) -> None:
    subscription_id = await _checkout(api.provider())
    api.subscriptions[subscription_id]["status"] = paypal_status
    delivery = api.subscription_event(subscription_id)

    event = await api.provider().handle_webhook(delivery.payload, delivery.headers)

    assert event.subscription is not None
    assert event.subscription.status is status
    assert event.subscription.current_period_end is None


async def test_if_the_first_payment_fails_it_is_still_waited_for(api: FakePayPal) -> None:
    """PayPal already calls the subscription active, but nothing was ever paid."""
    subscription_id = api.pay(await _checkout(api.provider()))
    api.fail_renewal(subscription_id)
    del api.subscriptions[subscription_id]["billing_info"]["last_payment"]
    delivery = api.subscription_event(subscription_id)

    event = await api.provider().handle_webhook(delivery.payload, delivery.headers)

    assert event.subscription is not None
    assert event.subscription.status is SubscriptionStatus.PENDING


async def test_a_payment_also_reports_the_renewed_subscription(api: FakePayPal) -> None:
    """There is no other event that tells the new period, or that it's no longer past due."""
    subscription_id = api.pay(await _checkout(api.provider()))
    billing = api.subscriptions[subscription_id]["billing_info"]
    billing["next_billing_time"] = "2030-01-31T10:00:00Z"
    delivery = api.payment_event(subscription_id)

    event = await api.provider().handle_webhook(delivery.payload, delivery.headers)

    assert event.subscription is not None
    assert event.subscription.status is SubscriptionStatus.ACTIVE
    assert event.subscription.current_period_end is not None
    assert event.subscription.current_period_end.isoformat() == "2030-01-31T10:00:00+00:00"


@pytest.mark.parametrize("custom_id", [None, "", "order:7", f"{PLAN.id}", f"{PLAN.id}:"])
async def test_data_of_other_software_is_not_taken_for_ours(
    api: FakePayPal, custom_id: str | None
) -> None:
    subscription_id = await _checkout(api.provider())
    api.subscriptions[subscription_id]["custom_id"] = custom_id
    delivery = api.subscription_event(subscription_id)

    event = await api.provider().handle_webhook(delivery.payload, delivery.headers)

    assert event.subscription is not None
    assert (event.subscription.org_id, event.subscription.plan_id) == (None, None)


# --- Payments as invoices ------------------------------------------------------


def _sale(**changes: Any) -> dict[str, Any]:
    return {
        "id": "S1",
        "state": "completed",
        "amount": {"total": "29.05", "currency": "USD"},
        "create_time": "2026-01-31T10:00:00.123Z",
        **changes,
    }


@pytest.mark.parametrize(
    ("state", "status"),
    [
        ("pending", InvoiceStatus.OPEN),
        ("completed", InvoiceStatus.PAID),
        ("partially_refunded", InvoiceStatus.PAID),
        ("refunded", InvoiceStatus.PAID),
        ("denied", InvoiceStatus.UNCOLLECTIBLE),
    ],
)
async def test_every_state_of_a_payment_is_known(
    api: FakePayPal, state: str, status: InvoiceStatus
) -> None:
    api.invoices["S1"] = _sale(state=state)

    assert (await api.provider().get_invoice("S1")).status is status


@pytest.mark.parametrize(
    ("total", "currency", "amount"),
    [("29.05", "USD", 2_905), ("29", "USD", 2_900), ("2900", "JPY", 2_900), ("-1.10", "EUR", -110)],
)
async def test_amounts_are_read_exactly(
    api: FakePayPal, total: str, currency: str, amount: int
) -> None:
    api.invoices["S1"] = _sale(amount={"total": total, "currency": currency})

    assert (await api.provider().get_invoice("S1")).amount_cents == amount


@pytest.mark.parametrize("total", ["29.055", "NaN", "Infinity", "many", "", None])
async def test_an_impossible_amount_is_an_error(api: FakePayPal, total: str | None) -> None:
    api.invoices["S1"] = _sale(amount={"total": total, "currency": "USD"})

    with pytest.raises(PaymentProviderError, match="malformed response"):
        await api.provider().get_invoice("S1")


async def test_a_payment_for_something_else_has_no_subscription(api: FakePayPal) -> None:
    delivery = api.event("sale", _sale(), NOW)

    event = await api.provider().handle_webhook(delivery.payload, delivery.headers)

    assert event.subscription is None
    assert event.invoice is not None
    assert event.invoice.subscription_id is None


# --- Cancelling ----------------------------------------------------------------


async def test_what_was_never_approved_cannot_be_cancelled(api: FakePayPal) -> None:
    subscription_id = await _checkout(api.provider())

    with pytest.raises(PaymentProviderError) as error:
        await api.provider().cancel_subscription(subscription_id)

    assert str(error.value) == "PayPal request failed: status=422 code=UNPROCESSABLE_ENTITY"


@pytest.mark.parametrize(
    ("values", "name"),
    [
        (("", "b", "c"), "PAYPAL_CLIENT_ID"),
        (("a", "", "c"), "PAYPAL_CLIENT_SECRET"),
        (("a", "b", ""), "PAYPAL_WEBHOOK_ID"),
    ],
)
def test_all_credentials_are_required(values: tuple[str, str, str], name: str) -> None:
    client_id, client_secret, webhook_id = values

    with pytest.raises(PaymentProviderError, match=f"^{name} is not set$"):
        PayPalProvider(client_id, SecretStr(client_secret), webhook_id)


async def test_nothing_of_an_error_is_logged(
    api: FakePayPal, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api.failures = [api.refusal()]

    with pytest.raises(PaymentProviderError):
        await api.provider().get_invoice("1")

    assert "very-secret" not in caplog.text
