"""`PaymentProviderFactory` — resolves an `IPaymentProvider`, by default the active one.

Same registry pattern as `app.core.llm_provider_factory`. A new provider is one
new module that calls `register_payment_provider("<name>")` on its builder, plus
one new entry in `_PAYMENT_PROVIDER_MODULES`.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from importlib import import_module
from typing import Any

from app.core.config import ConfigService, get_config_service
from app.domain.billing.payments import IPaymentProvider

PaymentProviderBuilder = Callable[[dict[str, Any]], IPaymentProvider]

#: provider name (matches `system_config.payment.active`) -> builder taking the
#: resolved `payment` section.
PAYMENT_PROVIDER_REGISTRY: dict[str, PaymentProviderBuilder] = {}


def register_payment_provider(
    provider: str,
) -> Callable[[PaymentProviderBuilder], PaymentProviderBuilder]:
    """Decorator registering a builder as the factory for `provider`."""

    def _decorator(builder: PaymentProviderBuilder) -> PaymentProviderBuilder:
        PAYMENT_PROVIDER_REGISTRY[provider] = builder
        return builder

    return _decorator


#: Modules that self-register a builder when imported.
_PAYMENT_PROVIDER_MODULES: tuple[str, ...] = (
    "app.infrastructure.payment.stripe_provider",
    "app.infrastructure.payment.razorpay_provider",
    "app.infrastructure.payment.paypal_provider",
)


def _ensure_registered() -> None:
    for module_name in _PAYMENT_PROVIDER_MODULES:
        import_module(module_name)


class PaymentProviderFactory:
    """Resolves the active `IPaymentProvider`, or a certain one."""

    def __init__(self, config_service: ConfigService | None = None) -> None:
        self._config_service = config_service or get_config_service()
        _ensure_registered()

    async def get(self, provider: str | None = None) -> IPaymentProvider:
        """Return the provider for `system_config.payment.active`, or the one named `provider`.

        A subscription stays with the provider that sold it. So its webhooks and its
        cancellation need that one by name, also after another became active.

        Raises:
            ValueError: if no provider is registered under that name.
            PaymentProviderError: if the provider's credentials are missing.
        """
        # A Mongo section replaces the defaults wholesale, so a `payment` document
        # that omits some keys needs them filled back in.
        section = {
            **self._config_service.default_section("payment"),
            **await self._config_service.get("payment"),
        }
        name = section["active"] if provider is None else provider
        try:
            builder = PAYMENT_PROVIDER_REGISTRY[name]
        except KeyError as exc:
            known = sorted(PAYMENT_PROVIDER_REGISTRY)
            raise ValueError(
                f"No payment provider registered for {name!r}. Known providers: {known}"
            ) from exc
        return builder(section)


@lru_cache
def get_payment_provider_factory() -> PaymentProviderFactory:
    """Return the process-wide cached `PaymentProviderFactory` (Singleton-via-DI)."""
    return PaymentProviderFactory()
