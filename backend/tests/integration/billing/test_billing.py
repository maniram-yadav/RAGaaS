"""STORY-055, STORY-055A: `/api/billing/*` over real databases, with the real `stripe` SDK.

Requests go through the process-wide factories, as in production. Only Stripe's
HTTP API is replaced, and webhooks are signed here the way Stripe documents it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl
from uuid import UUID, uuid4

import httpx
import pytest
import stripe
from httpx import AsyncClient
from jose import jwt

from app.core.config import get_config_service
from app.core.payment_provider_factory import get_payment_provider_factory
from app.core.repository_factory import get_repository_factory
from app.core.settings import get_settings
from app.domain.billing import (
    Invoice,
    InvoiceStatus,
    Plan,
    PlanInterval,
    Subscription,
    SubscriptionStatus,
)
from app.domain.users.entities import Role
from app.main import app

WEBHOOK_SECRET = "whsec_" + "integration"
WEBHOOK = "/api/billing/webhook/stripe"
CHECKOUT = "/api/billing/checkout-session"
CANCEL = "/api/billing/cancel"
SUBSCRIPTIONS = "/api/billing/subscriptions"
T0 = int(time.time()) - 1000
PERIOD_END = T0 + 30 * 86_400


@dataclass
class StripeApi:
    """Stripe's HTTP API: records the requests and answers with `status` and `body`."""

    requests: list[httpx.Request] = field(default_factory=list)
    status: int = 200
    body: dict[str, Any] = field(default_factory=dict)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)


@pytest.fixture(params=["postgres", "mongo"])
async def database(request: pytest.FixtureRequest, client: AsyncClient) -> str:
    """Every test runs on both databases, chosen like in production."""
    await get_config_service().set("db", {"active": request.param})
    return str(request.param)


@pytest.fixture(autouse=True)
def stripe_api(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[StripeApi]:
    api = StripeApi()

    def http_client(**_options: Any) -> stripe.HTTPClient:
        sdk_client = _HTTPXClient()
        sdk_client._client_async = httpx.AsyncClient(transport=httpx.MockTransport(api))
        return sdk_client

    _HTTPXClient = stripe.HTTPXClient
    monkeypatch.setattr(stripe, "HTTPXClient", http_client)
    monkeypatch.setattr(stripe.HTTPClient, "_sleep_time_seconds", lambda *_a, **_k: 0)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_" + "test_" + "integration")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("BILLING_RETURN_URL", "https://app.example.com/billing?tab=plan")
    get_settings.cache_clear()
    get_payment_provider_factory.cache_clear()
    yield api
    get_payment_provider_factory.cache_clear()


@pytest.fixture
async def plan(database: str) -> Plan:
    plan = Plan(uuid4(), "Team", 1_999, "EUR", PlanInterval.MONTH, {"max_docs": 5})
    await (await get_repository_factory().get_plan_repository()).add_if_missing(plan)
    return plan


@pytest.fixture
def org_id() -> str:
    return f"org-{uuid4()}"


# --- Helpers -------------------------------------------------------------------


async def _account(
    client: AsyncClient, org_id: str | None, role: Role = Role.OWNER
) -> dict[str, str]:
    """Create an account and return its `Authorization` header."""
    email = f"{uuid4()}@example.com"
    account = {"email": email, "password": "s3cret!!!", "name": "Someone"}
    assert (await client.post("/api/auth/signup", json=account)).status_code == 201
    users = await get_repository_factory().get_user_repository()
    user = await users.get_by_email(email)
    assert user is not None
    user.role, user.org_id = role, org_id  # No endpoint sets them.
    await users.update(user)
    login = await client.post("/api/auth/login", data={"username": email, "password": "s3cret!!!"})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _sub(plan: Plan, org_id: str, provider_id: str, status: str = "active") -> dict[str, Any]:
    return {
        "id": provider_id,
        "object": "subscription",
        "status": status,
        "current_period_end": PERIOD_END,
        "cancel_at_period_end": False,
        "metadata": {"org_id": org_id, "plan_id": str(plan.id)},
    }


def _inv(subscription_id: str | None, provider_id: str, status: str = "open") -> dict[str, Any]:
    return {
        "id": provider_id,
        "object": "invoice",
        "subscription": subscription_id,
        "total": 1_999,
        "currency": "eur",
        "status": status,
        "created": T0,
    }


def _event(subject: dict[str, Any], at: int = T0, event_id: str | None = None) -> bytes:
    return json.dumps(
        {
            "id": event_id or f"evt_{uuid4().hex}",
            "object": "event",
            "type": f"{subject['object']}.updated",
            "created": at,
            "data": {"object": subject},
        },
        indent=2,  # Like Stripe, so parsing and serializing it again would break the signature.
    ).encode()


def _signed(payload: bytes, secret: str = WEBHOOK_SECRET, at: int | None = None) -> dict[str, str]:
    at = at or int(time.time())
    digest = hmac.new(secret.encode(), f"{at}.".encode() + payload, hashlib.sha256).hexdigest()
    return {"Stripe-Signature": f"t={at},v1={digest}", "Content-Type": "application/json"}


async def _deliver(client: AsyncClient, payload: bytes) -> int:
    response = await client.post(WEBHOOK, content=payload, headers=_signed(payload))
    return response.status_code


async def _subscriptions(org_id: str) -> list[Subscription]:
    return await (await get_repository_factory().get_subscription_repository()).list_by_org(org_id)


async def _invoices(subscription: Subscription) -> list[Invoice]:
    repository = await get_repository_factory().get_invoice_repository()
    return await repository.list_by_subscription(subscription.org_id, subscription.id)


def _seconds(shown: str) -> float:
    """A time from a response. Without a time zone it would be read as local time."""
    time_ = datetime.fromisoformat(shown)
    assert time_.tzinfo is not None
    return time_.timestamp()


async def _subscribed(
    client: AsyncClient, plan: Plan, org_id: str, status: str = "active"
) -> Subscription:
    """A subscription that came by a webhook."""
    provider_id = f"sub_{uuid4().hex}"
    assert await _deliver(client, _event(_sub(plan, org_id, provider_id, status))) == 204
    return next(
        subscription
        for subscription in await _subscriptions(org_id)
        if subscription.provider_subscription_id == provider_id
    )


# --- Webhook: signature --------------------------------------------------------


async def test_webhooks_that_are_not_signed_by_stripe_change_nothing(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    payload = _event(_sub(plan, org_id, "sub_forged"))
    tampered = payload.replace(org_id.encode(), f"org-{uuid4()}".encode())
    assert tampered != payload
    reserialized = json.dumps(json.loads(payload)).encode()

    for body, headers in [
        (tampered, _signed(payload)),
        (reserialized, _signed(payload)),
        (payload, _signed(payload, secret="whsec_other")),
        (payload, _signed(payload, at=int(time.time()) - 3600)),
        (payload, {"Stripe-Signature": "nonsense"}),
        (payload, {}),
    ]:
        response = await client.post(WEBHOOK, content=body, headers=headers)
        assert (response.status_code, response.json()) == (400, {"detail": "Invalid signature"})

    assert await _subscriptions(org_id) == []
    # The refused deliveries didn't use up the event.
    assert await _deliver(client, payload) == 204
    assert len(await _subscriptions(org_id)) == 1


async def test_an_unknown_provider_and_an_oversized_event_are_refused(
    client: AsyncClient, database: str
) -> None:
    assert (await client.post("/api/billing/webhook/nobody", content=b"{}")).status_code == 404
    too_large = b"x" * (1024 * 1024 + 1)
    assert (await client.post(WEBHOOK, content=too_large)).status_code == 413


async def test_without_the_secret_a_webhook_is_to_be_sent_again(
    client: AsyncClient, plan: Plan, org_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _event(_sub(plan, org_id, "sub_1"))
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "")
    get_settings.cache_clear()

    assert await _deliver(client, payload) == 503
    assert await _subscriptions(org_id) == []


# --- Webhook: what is stored ---------------------------------------------------


async def test_a_subscription_and_its_invoice_are_stored(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    sub_id, invoice_id = f"sub_{uuid4().hex}", f"in_{uuid4().hex}"

    assert await _deliver(client, _event(_sub(plan, org_id, sub_id))) == 204
    assert await _deliver(client, _event(_inv(sub_id, invoice_id, "paid"))) == 204

    (subscription,) = await _subscriptions(org_id)
    assert (subscription.plan_id, subscription.provider) == (plan.id, "stripe")
    assert subscription.provider_subscription_id == sub_id
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.current_period_end is not None
    assert subscription.current_period_end.timestamp() == PERIOD_END
    assert subscription.reported_at.timestamp() == T0
    (invoice,) = await _invoices(subscription)
    assert (invoice.provider_invoice_id, invoice.amount) == (invoice_id, 1_999)
    assert (invoice.currency, invoice.status) == ("EUR", InvoiceStatus.PAID)


async def test_a_duplicate_delivery_does_not_apply_the_event_again(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    """Both events have the same second, so only the remembered id tells the duplicate."""
    sub_id = f"sub_{uuid4().hex}"
    past_due = _event(_sub(plan, org_id, sub_id, "past_due"))
    active = _event(_sub(plan, org_id, sub_id, "active"))
    assert await _deliver(client, past_due) == 204
    assert await _deliver(client, active) == 204
    before = await _subscriptions(org_id)
    assert [subscription.status for subscription in before] == [SubscriptionStatus.ACTIVE]

    assert await _deliver(client, past_due) == 204

    assert await _subscriptions(org_id) == before


async def test_simultaneous_duplicates_make_one_subscription_and_one_invoice(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    sub_id = f"sub_{uuid4().hex}"
    for payload in (
        _event(_sub(plan, org_id, sub_id)),
        _event(_inv(sub_id, f"in_{uuid4().hex}", "paid")),
    ):
        codes = await asyncio.gather(*(_deliver(client, payload) for _ in range(8)))
        assert codes == [204] * 8

    (subscription,) = await _subscriptions(org_id)
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert len(await _invoices(subscription)) == 1


@pytest.mark.parametrize("failing", ["save", "mark_processed"])
async def test_a_delivery_that_failed_midway_is_applied_when_sent_again(
    client: AsyncClient,
    plan: Plan,
    org_id: str,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
) -> None:
    factory = get_repository_factory()
    repository = (
        await factory.get_subscription_repository()
        if failing == "save"
        else await factory.get_webhook_event_repository()
    )
    payload = _event(_sub(plan, org_id, f"sub_{uuid4().hex}"))

    async def _fail(*_args: object) -> None:
        raise ConnectionError("The database is gone")

    with monkeypatch.context() as patch:
        patch.setattr(type(repository), failing, _fail)
        # As the server would: an unexpected error is answered with a 500.
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as server:
            assert await _deliver(server, payload) == 500

    assert await _deliver(client, payload) == 204
    (subscription,) = await _subscriptions(org_id)
    assert subscription.status is SubscriptionStatus.ACTIVE


async def test_events_out_of_order_leave_the_newest_state(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    sub_id, invoice_id = f"sub_{uuid4().hex}", f"in_{uuid4().hex}"
    for status, at in [("canceled", T0 + 20), ("incomplete", T0), ("active", T0 + 10)]:
        assert await _deliver(client, _event(_sub(plan, org_id, sub_id, status), at)) == 204
    for status, at in [("paid", T0 + 20), ("draft", T0), ("open", T0 + 10)]:
        assert await _deliver(client, _event(_inv(sub_id, invoice_id, status), at)) == 204

    (subscription,) = await _subscriptions(org_id)
    assert subscription.status is SubscriptionStatus.CANCELED
    (invoice,) = await _invoices(subscription)
    assert invoice.status is InvoiceStatus.PAID


async def test_events_of_the_same_second_leave_the_most_advanced_state(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    sub_id, invoice_id = f"sub_{uuid4().hex}", f"in_{uuid4().hex}"
    for status in ("active", "incomplete"):
        assert await _deliver(client, _event(_sub(plan, org_id, sub_id, status))) == 204
    for status in ("paid", "open", "draft"):
        assert await _deliver(client, _event(_inv(sub_id, invoice_id, status))) == 204

    (subscription,) = await _subscriptions(org_id)
    assert subscription.status is SubscriptionStatus.ACTIVE
    (invoice,) = await _invoices(subscription)
    assert invoice.status is InvoiceStatus.PAID


async def test_an_invoice_before_its_subscription_is_stored_when_sent_again(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    sub_id = f"sub_{uuid4().hex}"
    invoice = _event(_inv(sub_id, f"in_{uuid4().hex}", "paid"))

    assert await _deliver(client, invoice) == 503
    assert await _deliver(client, _event(_sub(plan, org_id, sub_id))) == 204
    assert await _deliver(client, invoice) == 204

    (subscription,) = await _subscriptions(org_id)
    assert len(await _invoices(subscription)) == 1


async def test_a_sale_of_an_unknown_plan_is_not_dropped(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    unknown = Plan(uuid4(), "Gone", 1, "EUR", PlanInterval.MONTH, {})
    payload = _event(_sub(unknown, org_id, f"sub_{uuid4().hex}"))

    assert await _deliver(client, payload) == 503
    assert await _subscriptions(org_id) == []


async def test_events_about_anything_else_are_acknowledged(
    client: AsyncClient, database: str
) -> None:
    foreign = {**_sub(Plan(uuid4(), "", 1, "EUR", PlanInterval.MONTH, {}), "", "sub_foreign")}
    for subject in (
        {"id": "cus_1", "object": "customer"},
        {**foreign, "metadata": {}},
        _inv(None, "in_single"),
    ):
        assert await _deliver(client, _event(subject)) == 204


async def test_a_known_subscription_is_updated_without_its_metadata(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    known = await _subscribed(client, plan, org_id)
    changed = _sub(plan, org_id, known.provider_subscription_id, "canceled")

    assert await _deliver(client, _event({**changed, "metadata": {}}, T0 + 1)) == 204

    (subscription,) = await _subscriptions(org_id)
    assert (subscription.plan_id, subscription.status) == (plan.id, SubscriptionStatus.CANCELED)


# --- Checkout ------------------------------------------------------------------


async def test_checkout_sells_the_plan_to_the_users_organization(
    client: AsyncClient, plan: Plan, org_id: str, stripe_api: StripeApi
) -> None:
    stripe_api.body = {"id": "cs_1", "url": "https://checkout.stripe.com/1"}
    owner = await _account(client, org_id)

    response = await client.post(CHECKOUT, json={"plan_id": str(plan.id)}, headers=owner)

    assert response.status_code == 200, response.text
    assert response.json() == {"id": "cs_1", "url": "https://checkout.stripe.com/1"}
    (request,) = stripe_api.requests
    sent = dict(parse_qsl(request.content.decode()))
    assert sent["line_items[0][price_data][unit_amount]"] == "1999"
    assert sent["subscription_data[metadata][org_id]"] == org_id
    assert sent["subscription_data[metadata][plan_id]"] == str(plan.id)
    page = "https://app.example.com/billing?tab=plan&checkout="
    assert (sent["success_url"], sent["cancel_url"]) == (f"{page}success", f"{page}canceled")
    assert await _subscriptions(org_id) == []  # Only the webhook is proof of a sale.


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("trialing", 409),
        ("active", 409),
        ("past_due", 409),
        ("unpaid", 409),
        ("incomplete", 200),
        ("canceled", 200),
    ],
)
async def test_a_running_subscription_prevents_a_second_one(
    client: AsyncClient,
    plan: Plan,
    org_id: str,
    stripe_api: StripeApi,
    status: str,
    expected: int,
) -> None:
    stripe_api.body = {"id": "cs_1", "url": "https://checkout.stripe.com/1"}
    await _subscribed(client, plan, org_id, status)
    owner = await _account(client, org_id)

    response = await client.post(CHECKOUT, json={"plan_id": str(plan.id)}, headers=owner)

    assert response.status_code == expected, response.text
    assert len(stripe_api.requests) == (1 if expected == 200 else 0)


async def test_what_cannot_be_bought(
    client: AsyncClient, plan: Plan, org_id: str, stripe_api: StripeApi
) -> None:
    owner = await _account(client, org_id)
    free = Plan(uuid4(), "Free", 0, "EUR", PlanInterval.MONTH, {})
    await (await get_repository_factory().get_plan_repository()).add_if_missing(free)

    async def code(plan_id: object) -> int:
        response = await client.post(CHECKOUT, json={"plan_id": str(plan_id)}, headers=owner)
        return response.status_code

    assert await code(uuid4()) == 404
    assert await code(free.id) == 400
    assert await code("x") == 422
    assert stripe_api.requests == []
    stripe_api.status, stripe_api.body = 500, {"error": {"message": "internal detail"}}
    response = await client.post(CHECKOUT, json={"plan_id": str(plan.id)}, headers=owner)
    assert response.status_code == 503
    assert "internal detail" not in response.text


# --- Who may do it, and cancelling ---------------------------------------------


async def test_members_of_an_organization_can_neither_buy_nor_cancel(
    client: AsyncClient, plan: Plan, org_id: str, stripe_api: StripeApi
) -> None:
    await _subscribed(client, plan, org_id)
    member = await _account(client, org_id, Role.MEMBER)
    body = {"plan_id": str(plan.id)}

    assert (await client.post(CHECKOUT, json=body, headers=member)).status_code == 403
    assert (await client.post(CANCEL, headers=member)).status_code == 403
    assert (await client.post(CHECKOUT, json=body)).status_code == 401
    assert (await client.post(CANCEL)).status_code == 401
    assert stripe_api.requests == []


async def test_a_user_without_an_organization_buys_for_themselves(
    client: AsyncClient, plan: Plan, stripe_api: StripeApi
) -> None:
    stripe_api.body = {"id": "cs_1", "url": "https://checkout.stripe.com/1"}
    user = await _account(client, None, Role.MEMBER)  # What signup gives.
    user_id = jwt.get_unverified_claims(user["Authorization"].removeprefix("Bearer "))["sub"]

    response = await client.post(CHECKOUT, json={"plan_id": str(plan.id)}, headers=user)

    assert response.status_code == 200, response.text
    sent = dict(parse_qsl(stripe_api.requests[0].content.decode()))
    assert sent["subscription_data[metadata][org_id]"] == user_id


@pytest.mark.parametrize("named", [True, False])
async def test_cancelling_stops_the_renewal_and_keeps_the_paid_period(
    client: AsyncClient, plan: Plan, org_id: str, stripe_api: StripeApi, named: bool
) -> None:
    subscription = await _subscribed(client, plan, org_id)
    provider_id = subscription.provider_subscription_id
    stripe_api.body = {**_sub(plan, org_id, provider_id), "cancel_at_period_end": True}
    owner = await _account(client, org_id)
    # Another provider became active since.
    await get_config_service().set("payment", {"active": "other"})

    body = {"subscription_id": str(subscription.id)} if named else None
    response = await client.post(CANCEL, json=body, headers=owner)

    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer.pop("current_period_end") is not None
    assert answer == {
        "subscription_id": str(subscription.id),
        "status": "active",
        "cancel_at_period_end": True,
    }
    (request,) = stripe_api.requests
    assert request.url.path == f"/v1/subscriptions/{provider_id}"
    assert await _subscriptions(org_id) == [subscription]  # Left to the webhook.


async def test_another_organization_cannot_cancel_a_subscription(
    client: AsyncClient, plan: Plan, org_id: str, stripe_api: StripeApi
) -> None:
    subscription = await _subscribed(client, plan, org_id)
    other_org = f"org-{uuid4()}"
    for role in (Role.OWNER, Role.ADMIN):
        stranger = await _account(client, other_org, role)
        foreign, missing = [
            await client.post(CANCEL, json={"subscription_id": str(id_)}, headers=stranger)
            for id_ in (subscription.id, uuid4())
        ]
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json() == missing.json()
        assert (await client.post(CANCEL, headers=stranger)).status_code == 404

    assert stripe_api.requests == []
    assert await _subscriptions(org_id) == [subscription]


async def test_of_several_subscriptions_one_has_to_be_named(
    client: AsyncClient, plan: Plan, org_id: str, stripe_api: StripeApi
) -> None:
    ids: list[UUID] = [(await _subscribed(client, plan, org_id)).id for _ in range(2)]
    ended = await _subscribed(client, plan, org_id, "canceled")
    owner = await _account(client, org_id)

    response = await client.post(CANCEL, headers=owner)

    assert response.status_code == 409
    assert all(str(id_) in response.json()["detail"] for id_ in ids)
    assert str(ended.id) not in response.text
    gone = await client.post(CANCEL, json={"subscription_id": str(ended.id)}, headers=owner)
    assert gone.status_code == 404
    assert stripe_api.requests == []


async def test_a_failed_cancellation_says_so(
    client: AsyncClient, plan: Plan, org_id: str, stripe_api: StripeApi
) -> None:
    await _subscribed(client, plan, org_id)
    owner = await _account(client, org_id)
    stripe_api.status, stripe_api.body = 500, {"error": {"message": "internal detail"}}

    response = await client.post(CANCEL, headers=owner)

    assert response.status_code == 503
    assert "internal detail" not in response.text


# --- Showing subscriptions and invoices (STORY-055A) ---------------------------


async def test_reported_subscriptions_and_invoices_are_shown(
    client: AsyncClient, plan: Plan, org_id: str, stripe_api: StripeApi
) -> None:
    sub_id, old_id, new_id = (f"{kind}_{uuid4().hex}" for kind in ("sub", "in", "in"))
    later = {**_inv(sub_id, new_id, "open"), "created": T0 + 60, "total": -500}
    for subject in (_sub(plan, org_id, sub_id), _inv(sub_id, old_id, "paid"), later):
        assert await _deliver(client, _event(subject)) == 204
    owner = await _account(client, org_id)

    response = await client.get(SUBSCRIPTIONS, headers=owner)

    assert response.status_code == 200, response.text
    (stored,) = await _subscriptions(org_id)
    new, old = await _invoices(stored)
    # Everything that is returned, so nothing of the provider's ids or `reported_at`.
    (shown,) = response.json()
    assert _seconds(shown.pop("current_period_end")) == PERIOD_END
    issued = [_seconds(invoice.pop("issued_at")) for invoice in shown["invoices"]]
    assert issued == [T0 + 60, T0]
    assert shown == {
        "id": str(stored.id),
        "plan": {"id": str(plan.id), "name": "Team"},
        "provider": "stripe",
        "status": "active",
        "invoices": [
            {"id": str(new.id), "amount": -500, "currency": "EUR", "status": "open"},
            {"id": str(old.id), "amount": 1_999, "currency": "EUR", "status": "paid"},
        ],
    }
    assert stripe_api.requests == []


async def test_all_subscriptions_are_shown_last_reported_first(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    sub_ids = [f"sub_{uuid4().hex}" for _ in range(3)]
    for sub_id, status, at in zip(
        sub_ids, ("canceled", "active", "incomplete"), (T0 + 10, T0 + 20, T0), strict=True
    ):
        assert await _deliver(client, _event(_sub(plan, org_id, sub_id, status), at)) == 204
        invoice = _inv(sub_id, f"in_{uuid4().hex}", "paid")
        assert await _deliver(client, _event({**invoice, "total": at - T0})) == 204
    owner = await _account(client, org_id)

    shown = (await client.get(SUBSCRIPTIONS, headers=owner)).json()

    assert [item["status"] for item in shown] == ["active", "canceled", "pending"]
    assert [item["id"] for item in shown] == [str(s.id) for s in await _subscriptions(org_id)]
    # Each has its own invoice.
    assert [[i["amount"] for i in item["invoices"]] for item in shown] == [[20], [10], [0]]


async def test_a_subscription_without_an_end_date_is_shown(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    """Stripe always gives a date, other providers don't."""
    now = datetime.now(UTC)
    status = SubscriptionStatus.PENDING
    subscription = Subscription(org_id, plan.id, "paypal", f"I-{uuid4().hex}", status, None, now)
    await (await get_repository_factory().get_subscription_repository()).save(subscription)

    response = await client.get(SUBSCRIPTIONS, headers=await _account(client, org_id))

    assert response.json() == [
        {
            "id": str(subscription.id),
            "plan": {"id": str(plan.id), "name": "Team"},
            "provider": "paypal",
            "status": "pending",
            "current_period_end": None,
            "invoices": [],
        }
    ]


async def test_an_organization_sees_nothing_of_another_one(
    client: AsyncClient, plan: Plan, org_id: str
) -> None:
    other_org = f"org-{uuid4()}"
    shown = {}
    for org in (org_id, other_org):
        subscription = await _subscribed(client, plan, org)
        invoice = _inv(subscription.provider_subscription_id, f"in_{uuid4().hex}", "paid")
        assert await _deliver(client, _event(invoice)) == 204
        (stored,) = await _invoices(subscription)
        shown[org] = [(str(subscription.id), [str(stored.id)])]

    async def seen(org: str | None, role: Role) -> list[tuple[str, list[str]]]:
        response = await client.get(SUBSCRIPTIONS, headers=await _account(client, org, role))
        assert response.status_code == 200, response.text
        return [(s["id"], [i["id"] for i in s["invoices"]]) for s in response.json()]

    for role in (Role.OWNER, Role.ADMIN):
        assert await seen(org_id, role) == shown[org_id]
        assert await seen(other_org, role) == shown[other_org]
        assert await seen(f"org-{uuid4()}", role) == []
        assert await seen(None, role) == []


async def test_who_may_see_subscriptions(client: AsyncClient, plan: Plan, org_id: str) -> None:
    await _subscribed(client, plan, org_id)
    member = await _account(client, org_id, Role.MEMBER)
    alone = await _account(client, None, Role.MEMBER)  # What signup gives.
    user_id = jwt.get_unverified_claims(alone["Authorization"].removeprefix("Bearer "))["sub"]
    own = await _subscribed(client, plan, user_id)

    assert (await client.get(SUBSCRIPTIONS)).status_code == 401
    forged = {"Authorization": "Bearer nonsense"}
    assert (await client.get(SUBSCRIPTIONS, headers=forged)).status_code == 401
    assert (await client.get(SUBSCRIPTIONS, headers=member)).status_code == 403
    response = await client.get(SUBSCRIPTIONS, headers=alone)
    assert [item["id"] for item in response.json()] == [str(own.id)]


async def test_without_subscriptions_the_list_is_empty(
    client: AsyncClient, database: str, org_id: str
) -> None:
    response = await client.get(SUBSCRIPTIONS, headers=await _account(client, org_id))

    assert (response.status_code, response.json()) == (200, [])


async def test_a_subscription_is_shown_if_its_plan_is_gone(
    client: AsyncClient, plan: Plan, org_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _subscribed(client, plan, org_id)
    owner = await _account(client, org_id)
    plans = await get_repository_factory().get_plan_repository()
    remaining = [stored for stored in await plans.list_all() if stored.id != plan.id]

    async def _list_all(_self: object) -> list[Plan]:
        return remaining

    # Nothing deletes plans, and Postgres refuses to delete one that was sold.
    monkeypatch.setattr(type(plans), "list_all", _list_all)
    response = await client.get(SUBSCRIPTIONS, headers=owner)

    assert response.status_code == 200, response.text
    assert response.json()[0]["plan"] == {"id": str(plan.id), "name": None}
