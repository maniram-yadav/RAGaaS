"""The contract of `IPaymentProvider`, for every provider over a fake of its API."""

from __future__ import annotations

import json
import traceback
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
import stripe

from app.domain.billing import (
    CheckoutSession,
    InvoiceStatus,
    IPaymentProvider,
    PaymentProviderError,
    Plan,
    PlanInterval,
    SubscriptionStatus,
    WebhookVerificationError,
)
from app.infrastructure.payment import http_api
from app.infrastructure.payment.paypal_provider import PayPalProvider
from app.infrastructure.payment.razorpay_provider import RazorpayProvider
from app.infrastructure.payment.stripe_provider import StripeProvider
from tests.contract.framework import Contract
from tests.contract.payment_backends import (
    MONTH,
    NOW,
    SECRET,
    WEBHOOK_SECRET,
    Delivery,
    FakePaymentApi,
    FakePayPal,
    FakeRazorpay,
    FakeStripe,
    Sale,
)

PLAN = Plan(
    id=UUID("5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0002"),
    name="Pro",
    price_cents=2_900,
    currency="USD",
    interval=PlanInterval.YEAR,
    quotas_json={},
)
#: As long as a stored one can be.
ORG_ID = "org-" + "x" * 60

Call = Callable[[IPaymentProvider], Awaitable[object]]


async def _checkout(provider: IPaymentProvider, plan: Plan = PLAN) -> CheckoutSession:
    return await provider.create_checkout_session(
        plan=plan, org_id=ORG_ID, success_url="https://a/ok?x=1&y=2", cancel_url="https://a/no"
    )


async def _receive(api: FakePaymentApi, delivery: Delivery):  # type: ignore[no-untyped-def]
    return await api.provider().handle_webhook(delivery.payload, delivery.headers)


CALLS = [
    pytest.param(_checkout, id="create_checkout_session"),
    pytest.param(lambda provider: provider.cancel_subscription("sub_1"), id="cancel_subscription"),
    pytest.param(lambda provider: provider.get_invoice("in_1"), id="get_invoice"),
]


class PaymentProviderContract(Contract):
    interface = IPaymentProvider
    api_class: type[FakePaymentApi]

    @pytest.fixture
    def api(self) -> FakePaymentApi:
        return self.api_class()

    @pytest.fixture
    def subject(self, api: FakePaymentApi) -> IPaymentProvider:
        return api.provider()

    @pytest.fixture
    async def subscription_id(self, api: FakePaymentApi) -> str:
        """A subscription that was sold by the provider and is paid."""
        return api.pay((await _checkout(api.provider())).id)

    @pytest.fixture(autouse=True)
    def _retry_immediately(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(stripe.HTTPClient, "_sleep_time_seconds", lambda *_a, **_k: 0)
        monkeypatch.setattr(http_api, "_RETRY_DELAY", 0)

    # --- Selling ---------------------------------------------------------------

    @pytest.mark.parametrize("interval", list(PlanInterval))
    async def test_a_checkout_sells_the_plan_at_its_price(
        self, api: FakePaymentApi, interval: PlanInterval
    ) -> None:
        plan = Plan(PLAN.id, "Pro", 2_950, "EUR", interval, {})

        session = await _checkout(api.provider(), plan)

        assert session.id
        assert session.url.startswith("https://")
        assert api.sale() == Sale("2950", "EUR", interval.value)

    async def test_the_customer_is_sent_back_if_the_provider_can_do_that(
        self, api: FakePaymentApi
    ) -> None:
        await _checkout(api.provider())

        expected = ("https://a/ok?x=1&y=2", "https://a/no") if api.returns_customer else None
        assert api.return_urls() == expected

    async def test_what_is_bought_is_reported_with_our_ids(
        self, api: FakePaymentApi, subscription_id: str
    ) -> None:
        event = await _receive(api, api.subscription_event(subscription_id))

        assert event.occurred_at == datetime.fromtimestamp(NOW, UTC)
        sold = event.subscription
        assert sold is not None
        assert (sold.id, sold.org_id, sold.plan_id) == (subscription_id, ORG_ID, PLAN.id)
        assert sold.status is SubscriptionStatus.ACTIVE
        assert sold.current_period_end == datetime.fromtimestamp(NOW + MONTH, UTC)
        assert sold.cancel_at_period_end is False

    async def test_what_other_software_sold_has_none_of_our_ids(self, api: FakePaymentApi) -> None:
        event = await _receive(api, api.subscription_event(api.sell_elsewhere()))

        assert event.subscription is not None
        assert (event.subscription.org_id, event.subscription.plan_id) == (None, None)

    # --- Renewals and invoices -------------------------------------------------

    async def test_a_payment_is_reported_as_a_paid_invoice(
        self, api: FakePaymentApi, subscription_id: str
    ) -> None:
        event = await _receive(api, api.payment_event(subscription_id))

        invoice = event.invoice
        assert invoice is not None
        assert invoice.subscription_id == subscription_id
        assert (invoice.amount_cents, invoice.currency) == (2_905, "USD")
        assert invoice.status is InvoiceStatus.PAID
        assert invoice.issued_at == datetime.fromtimestamp(NOW, UTC)
        stored = await api.provider().get_invoice(invoice.id)
        assert (stored.id, stored.subscription_id) == (invoice.id, subscription_id)
        assert (stored.amount_cents, stored.currency) == (2_905, "USD")
        assert (stored.status, stored.issued_at) == (InvoiceStatus.PAID, invoice.issued_at)

    async def test_a_failed_renewal_is_past_due(
        self, api: FakePaymentApi, subscription_id: str
    ) -> None:
        api.fail_renewal(subscription_id)

        event = await _receive(api, api.subscription_event(subscription_id))

        assert event.subscription is not None
        assert event.subscription.status is SubscriptionStatus.PAST_DUE

    # --- Cancelling ------------------------------------------------------------

    async def test_cancelling_stops_the_renewal_and_can_be_repeated(
        self, api: FakePaymentApi, subscription_id: str
    ) -> None:
        assert api.will_renew(subscription_id)

        first = await api.provider().cancel_subscription(subscription_id)
        second = await api.provider().cancel_subscription(subscription_id)

        assert not api.will_renew(subscription_id)
        assert first == second
        assert (first.id, first.org_id, first.plan_id) == (subscription_id, ORG_ID, PLAN.id)
        if api.keeps_paid_period:
            assert first.status is SubscriptionStatus.ACTIVE
            assert first.cancel_at_period_end
            assert first.current_period_end == datetime.fromtimestamp(NOW + MONTH, UTC)
        else:
            # Not what the interface calls normal, but it must be reported as it is.
            assert first.status is SubscriptionStatus.CANCELED
            assert not first.cancel_at_period_end

    async def test_the_end_is_reported(self, api: FakePaymentApi, subscription_id: str) -> None:
        api.finish(subscription_id)

        event = await _receive(api, api.subscription_event(subscription_id))

        assert event.subscription is not None
        assert event.subscription.status is SubscriptionStatus.CANCELED

    # --- Webhooks --------------------------------------------------------------

    async def test_a_repeated_delivery_is_the_same_event(
        self, api: FakePaymentApi, subscription_id: str
    ) -> None:
        delivery = api.payment_event(subscription_id)

        first, second = await _receive(api, delivery), await _receive(api, delivery)
        other = await _receive(api, api.payment_event(subscription_id))

        assert first.id
        assert first == second
        assert other.id != first.id

    async def test_events_about_anything_else_can_be_ignored(self, api: FakePaymentApi) -> None:
        event = await _receive(api, api.unrelated_event())

        assert event.id
        assert (event.subscription, event.invoice) == (None, None)

    @pytest.mark.parametrize("change", [str.upper, str.lower])
    async def test_the_case_of_header_names_does_not_matter(
        self, api: FakePaymentApi, change: Callable[[str], str]
    ) -> None:
        sent = api.unrelated_event()
        headers = {change(name): value for name, value in sent.headers.items()}

        assert (await _receive(api, Delivery(sent.payload, headers))).id

    async def test_forged_events_are_refused(
        self, api: FakePaymentApi, subscription_id: str
    ) -> None:
        sent, other = api.payment_event(subscription_id), api.payment_event(subscription_id)
        reserialized = json.dumps(json.loads(sent.payload)).encode()
        nonsense = {name: "nonsense" for name in sent.headers}
        foreign = {name: "\u00e9" for name in sent.headers}
        empty = {name: "" for name in sent.headers}

        for payload, headers in [
            (sent.payload.replace(subscription_id.encode(), b"sub_2"), sent.headers),
            (reserialized, sent.headers),
            (other.payload, sent.headers),
            (b"", sent.headers),
            (b"\xff", sent.headers),
            (b"{", sent.headers),
            (sent.payload, {}),
            (sent.payload, empty),
            (sent.payload, nonsense),
            (sent.payload, foreign),
        ]:
            with pytest.raises(WebhookVerificationError) as error:
                await api.provider().handle_webhook(payload, headers)
            assert error.value.__context__ is None

    async def test_an_event_for_another_endpoint_is_refused(
        self, api: FakePaymentApi, subscription_id: str
    ) -> None:
        sent = api.subscription_event(subscription_id)

        with pytest.raises(WebhookVerificationError):
            await api.provider("another").handle_webhook(sent.payload, sent.headers)

    async def test_a_genuine_but_malformed_event_is_not_a_forgery(
        self, api: FakePaymentApi
    ) -> None:
        with pytest.raises(PaymentProviderError, match="malformed event") as error:
            await _receive(api, api.malformed_event())

        assert not isinstance(error.value, WebhookVerificationError)
        assert error.value.__context__ is None

    # --- Failing requests ------------------------------------------------------

    @pytest.mark.parametrize("call", CALLS)
    @pytest.mark.parametrize("failure", ["refused", "temporary", "network"])
    async def test_failures_are_errors_without_secrets(
        self, api: FakePaymentApi, call: Call, failure: str
    ) -> None:
        api.failures = [
            httpx.ConnectError(f"no route {SECRET}")
            if failure == "network"
            else api.refusal(400 if failure == "refused" else 503)
            for _ in range(10)
        ]

        with pytest.raises(PaymentProviderError, match="request failed") as error:
            await call(api.provider())

        shown = "".join(traceback.format_exception(error.value))
        for secret in (SECRET, WEBHOOK_SECRET):
            assert secret not in shown

    @pytest.mark.parametrize("failure", [503, 500, None])
    async def test_a_short_failure_is_not_noticed(
        self, api: FakePaymentApi, subscription_id: str, failure: int | None
    ) -> None:
        def fail_twice() -> None:
            api.failures = [
                httpx.ConnectError("no route") if failure is None else api.refusal(failure)
                for _ in range(2)
            ]

        invoice = (await _receive(api, api.payment_event(subscription_id))).invoice
        assert invoice is not None
        fail_twice()
        assert (await api.provider().get_invoice(invoice.id)).id == invoice.id
        fail_twice()
        await _checkout(api.provider())
        fail_twice()
        await api.provider().cancel_subscription(subscription_id)
        assert not api.will_renew(subscription_id)

    @pytest.mark.parametrize("call", CALLS)
    @pytest.mark.parametrize("answer", ["", "{}", "[]", "null", "text", '{"id": 1, "status": "x"}'])
    async def test_an_answer_that_makes_no_sense_is_an_error(
        self, api: FakePaymentApi, call: Call, answer: str
    ) -> None:
        api.garbage = answer

        with pytest.raises(PaymentProviderError, match="request failed"):
            await call(api.provider())


class TestStripeProvider(PaymentProviderContract):
    implementation = StripeProvider
    api_class = FakeStripe


class TestRazorpayProvider(PaymentProviderContract):
    implementation = RazorpayProvider
    api_class = FakeRazorpay


class TestPayPalProvider(PaymentProviderContract):
    implementation = PayPalProvider
    api_class = FakePayPal
