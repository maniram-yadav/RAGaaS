"""`PaymentProviderFactory`: config-driven, registry-based resolution."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

import pytest

from app.core.config import ConfigService
from app.core.payment_provider_factory import (
    PAYMENT_PROVIDER_REGISTRY,
    PaymentProviderFactory,
    register_payment_provider,
)
from app.core.settings import Settings
from app.domain.billing import (
    CheckoutSession,
    IPaymentProvider,
    PaymentProviderError,
    Plan,
    ProviderInvoice,
    ProviderSubscription,
    WebhookEvent,
)

# Importing them registers them, before the fixture below snapshots the registry.
from app.infrastructure.payment.paypal_provider import PayPalProvider
from app.infrastructure.payment.razorpay_provider import RazorpayProvider
from app.infrastructure.payment.stripe_provider import StripeProvider
from tests.unit.core.test_config import FakeSystemConfigCollection


class _FakeProvider(IPaymentProvider):
    async def create_checkout_session(
        self, *, plan: Plan, org_id: str, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        raise NotImplementedError

    async def handle_webhook(self, payload: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        raise NotImplementedError

    async def cancel_subscription(self, provider_subscription_id: str) -> ProviderSubscription:
        raise NotImplementedError

    async def get_invoice(self, provider_invoice_id: str) -> ProviderInvoice:
        raise NotImplementedError


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "stripe_secret_key": "key",
        "stripe_webhook_secret": "secret",
        "payment_active": "stripe",
    }
    return Settings(_env_file=None, **{**values, **overrides})


def _config(payment: dict[str, Any] | None = None, **overrides: Any) -> ConfigService:
    stored = None if payment is None else {"payment": payment}
    return ConfigService(FakeSystemConfigCollection(stored), _settings(**overrides))


def _use_settings(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> None:
    monkeypatch.setattr(
        "app.infrastructure.payment.stripe_provider.get_settings", lambda: _settings(**overrides)
    )


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    _use_settings(monkeypatch)
    original = dict(PAYMENT_PROVIDER_REGISTRY)
    yield
    PAYMENT_PROVIDER_REGISTRY.clear()
    PAYMENT_PROVIDER_REGISTRY.update(original)


async def test_get_returns_the_configured_provider() -> None:
    config = _config({"active": "stripe"}, payment_active="other")

    assert isinstance(await PaymentProviderFactory(config).get(), StripeProvider)


@pytest.mark.parametrize("payment", [None, {}])
async def test_env_default_fills_what_is_missing_from_mongo(
    payment: dict[str, Any] | None,
) -> None:
    register_payment_provider("fake")(lambda _section: _FakeProvider())

    provider = await PaymentProviderFactory(_config(payment, payment_active="fake")).get()

    assert isinstance(provider, _FakeProvider)


async def test_new_provider_needs_only_a_registry_entry_and_follows_config_changes() -> None:
    sections: list[dict[str, Any]] = []

    @register_payment_provider("fake")
    def _build(section: dict[str, Any]) -> IPaymentProvider:
        sections.append(section)
        return _FakeProvider()

    config = _config({"active": "stripe"})
    factory = PaymentProviderFactory(config)
    assert isinstance(await factory.get(), StripeProvider)

    await config.set("payment", {"active": "fake", "setting": 1})

    assert isinstance(await factory.get(), _FakeProvider)
    assert sections == [{"active": "fake", "setting": 1}]


async def test_a_provider_that_is_no_longer_active_is_still_available_by_name() -> None:
    register_payment_provider("fake")(lambda _section: _FakeProvider())
    factory = PaymentProviderFactory(_config({"active": "fake"}))

    assert isinstance(await factory.get("stripe"), StripeProvider)


@pytest.mark.parametrize("name", [None, "does-not-exist", ""])
async def test_unregistered_provider_raises(name: str | None) -> None:
    factory = PaymentProviderFactory(_config({"active": "does-not-exist"}))

    with pytest.raises(ValueError, match="No payment provider registered for .*'stripe'"):
        await factory.get(name)


@pytest.mark.parametrize("name", ["STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET"])
async def test_a_missing_secret_raises(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    _use_settings(monkeypatch, **{name.lower(): ""})

    with pytest.raises(PaymentProviderError, match=name):
        await PaymentProviderFactory(_config()).get()


NEW_PROVIDERS = [
    pytest.param(
        "razorpay",
        RazorpayProvider,
        ["RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"],
        id="razorpay",
    ),
    pytest.param(
        "paypal",
        PayPalProvider,
        ["PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_WEBHOOK_ID"],
        id="paypal",
    ),
]


@pytest.mark.parametrize(("name", "provider_class", "variables"), NEW_PROVIDERS)
async def test_the_other_providers_are_built_from_their_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    provider_class: type[IPaymentProvider],
    variables: list[str],
) -> None:
    def use(**values: str) -> None:
        settings = _settings(**{variable.lower(): value for variable, value in values.items()})
        monkeypatch.setattr(
            f"app.infrastructure.payment.{name}_provider.get_settings", lambda: settings
        )

    factory = PaymentProviderFactory(_config({"active": name}))
    use(**dict.fromkeys(variables, "value"))
    assert isinstance(await factory.get(), provider_class)

    for missing in variables:
        use(**{**dict.fromkeys(variables, "value"), missing: ""})
        with pytest.raises(PaymentProviderError, match=f"^{missing} is not set$"):
            await factory.get()
