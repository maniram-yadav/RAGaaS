"""`ModerationProviderFactory` — resolves the active `IModerationProvider`.

Same registry pattern as `app.core.llm_provider_factory`. A new provider is one
new module that calls `register_moderation_provider("<name>")` on its builder,
plus one new entry in `_MODERATION_PROVIDER_MODULES`.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from importlib import import_module
from typing import Any

from app.core.config import ConfigService, get_config_service
from app.domain.safety.moderation import IModerationProvider

ModerationProviderBuilder = Callable[[dict[str, Any]], IModerationProvider]

#: provider name (matches `system_config.safety.moderation.active`) -> builder
#: taking the resolved `safety.moderation` section.
MODERATION_PROVIDER_REGISTRY: dict[str, ModerationProviderBuilder] = {}


def register_moderation_provider(
    provider: str,
) -> Callable[[ModerationProviderBuilder], ModerationProviderBuilder]:
    """Decorator registering a builder as the factory for `provider`."""

    def _decorator(builder: ModerationProviderBuilder) -> ModerationProviderBuilder:
        MODERATION_PROVIDER_REGISTRY[provider] = builder
        return builder

    return _decorator


#: Modules that self-register a builder when imported.
_MODERATION_PROVIDER_MODULES: tuple[str, ...] = ("app.infrastructure.moderation.openai_provider",)


def _ensure_registered() -> None:
    for module_name in _MODERATION_PROVIDER_MODULES:
        import_module(module_name)


class ModerationProviderFactory:
    """Resolves the currently-active `IModerationProvider`."""

    def __init__(self, config_service: ConfigService | None = None) -> None:
        self._config_service = config_service or get_config_service()
        _ensure_registered()

    async def get(self) -> IModerationProvider:
        """Return the provider for `system_config.safety.moderation.active`.

        Raises:
            ValueError: if no provider is registered under that name.
            ModerationProviderError: if the provider's credentials are missing.
        """
        # A Mongo section replaces the defaults wholesale, so a `safety` document
        # that omits some keys needs them filled back in.
        configured = await self._config_service.get("safety")
        section = {
            **self._config_service.default_section("safety")["moderation"],
            **configured.get("moderation", {}),
        }
        active = section["active"]
        try:
            builder = MODERATION_PROVIDER_REGISTRY[active]
        except KeyError as exc:
            known = sorted(MODERATION_PROVIDER_REGISTRY)
            raise ValueError(
                f"No moderation provider registered for {active!r}. Known providers: {known}"
            ) from exc
        return builder(section)


@lru_cache
def get_moderation_provider_factory() -> ModerationProviderFactory:
    """Return the process-wide cached `ModerationProviderFactory` (Singleton-via-DI)."""
    return ModerationProviderFactory()
