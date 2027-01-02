"""STORY-057: `/api/billing/*` with every payment provider, over a real Postgres and MongoDB.

`test_billing.py` has the details with Stripe. This proves that the others fit into the
same flow: buying, webhooks that are repeated or come in any order, and cancelling.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

import pytest
from httpx import AsyncClient

from app.core.config import get_config_service
from app.core.payment_provider_factory import (
    PAYMENT_PROVIDER_REGISTRY,
    get_payment_provider_factory,
)
from app.domain.billing import Invoice, InvoiceStatus, Plan, Subscription, SubscriptionStatus
from app.infrastructure.payment import http_api
from tests.contract.payment_backends import (
    NOW,
    Delivery,
    FakePaymentApi,
    FakePayPal,
    FakeRazorpay,
    FakeStripe,
)
from tests.integration.billing.test_billing import (  # noqa: F401 (fixtures)
    CANCEL,
    CHECKOUT,
    _account,
    _invoices,
    _subscriptions,
    database,
    org_id,
    plan,
)


@pytest.fixture(params=[FakeStripe, FakeRazorpay, FakePayPal], ids=lambda api: api.name)
async def api(
    request: pytest.FixtureRequest,
    database: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[FakePaymentApi]:
    """The active provider."""
    fake: FakePaymentApi = request.param()
    # It is kept for the whole process, but every test has its own config service.
    get_payment_provider_factory.cache_clear()
    get_payment_provider_factory()  # Registers the real ones, which are replaced now.
    monkeypatch.setitem(PAYMENT_PROVIDER_REGISTRY, fake.name, lambda _section: fake.provider())
    monkeypatch.setattr(http_api, "_RETRY_DELAY", 0)
    await get_config_service().set("payment", {"active": fake.name})
    yield fake
    get_payment_provider_factory.cache_clear()


@pytest.fixture
async def buy(
    client: AsyncClient,
    api: FakePaymentApi,
    plan: Plan,  # noqa: F811
    org_id: str,  # noqa: F811
) -> Callable[[], str]:
    """Buys the plan through the endpoint, and returns the provider's subscription id."""
    owner = await _account(client, org_id)
    response = await client.post(CHECKOUT, json={"plan_id": str(plan.id)}, headers=owner)
    assert response.status_code == 200, response.text
    return lambda: api.pay(response.json()["id"])


async def _deliver(client: AsyncClient, api: FakePaymentApi, delivery: Delivery) -> int:
    response = await client.post(
        f"/api/billing/webhook/{api.name}", content=delivery.payload, headers=delivery.headers
    )
    return response.status_code


async def _stored(org_id: str) -> tuple[Subscription, list[Invoice]]:  # noqa: F811
    (subscription,) = await _subscriptions(org_id)
    return subscription, await _invoices(subscription)


async def test_a_sale_is_stored_once_however_often_it_is_delivered(
    client: AsyncClient,
    api: FakePaymentApi,
    buy: Callable[[], str],
    plan: Plan,  # noqa: F811
    org_id: str,  # noqa: F811
) -> None:
    subscription_id = buy()
    activated = api.subscription_event(subscription_id)
    paid = api.payment_event(subscription_id)
    assert await _deliver(client, api, activated) == 204
    assert await _deliver(client, api, paid) == 204
    before = await _stored(org_id)

    for delivery in (activated, paid):
        codes = await asyncio.gather(*(_deliver(client, api, delivery) for _ in range(4)))
        assert codes == [204] * 4

    assert await _stored(org_id) == before
    subscription, (invoice,) = before
    assert (subscription.plan_id, subscription.provider) == (plan.id, api.name)
    assert subscription.provider_subscription_id == subscription_id
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert (invoice.amount, invoice.currency) == (2_905, "USD")
    assert invoice.status is InvoiceStatus.PAID


async def test_a_duplicate_that_comes_later_does_not_undo_anything(
    client: AsyncClient,
    api: FakePaymentApi,
    buy: Callable[[], str],
    org_id: str,  # noqa: F811
) -> None:
    subscription_id = buy()
    activated = api.subscription_event(subscription_id, NOW)
    assert await _deliver(client, api, activated) == 204
    api.finish(subscription_id)
    assert await _deliver(client, api, api.subscription_event(subscription_id, NOW + 1)) == 204

    assert await _deliver(client, api, activated) == 204

    (subscription,) = await _subscriptions(org_id)
    assert subscription.status is SubscriptionStatus.CANCELED


async def test_events_out_of_order_leave_the_newest_state(
    client: AsyncClient,
    api: FakePaymentApi,
    buy: Callable[[], str],
    org_id: str,  # noqa: F811
) -> None:
    subscription_id = buy()
    activated = api.subscription_event(subscription_id, NOW)
    api.finish(subscription_id)
    ended = api.subscription_event(subscription_id, NOW + 10)

    assert await _deliver(client, api, ended) == 204
    assert await _deliver(client, api, activated) == 204

    (subscription,) = await _subscriptions(org_id)
    assert subscription.status is SubscriptionStatus.CANCELED


async def test_forged_events_change_nothing(
    client: AsyncClient,
    api: FakePaymentApi,
    buy: Callable[[], str],
    org_id: str,  # noqa: F811
) -> None:
    sent = api.subscription_event(buy())

    forged = Delivery(sent.payload + b" ", sent.headers)
    assert await _deliver(client, api, forged) == 400
    assert await _deliver(client, api, Delivery(sent.payload, {})) == 400

    assert await _subscriptions(org_id) == []


async def test_cancelling_through_the_provider_that_sold_it(
    client: AsyncClient,
    api: FakePaymentApi,
    buy: Callable[[], str],
    org_id: str,  # noqa: F811
) -> None:
    subscription_id = buy()
    assert await _deliver(client, api, api.subscription_event(subscription_id)) == 204
    await get_config_service().set("payment", {"active": "nobody"})
    owner = await _account(client, org_id)

    response = await client.post(CANCEL, headers=owner)

    assert response.status_code == 200, response.text
    assert not api.will_renew(subscription_id)
    assert response.json()["cancel_at_period_end"] is api.keeps_paid_period
    assert response.json()["status"] == ("active" if api.keeps_paid_period else "canceled")
